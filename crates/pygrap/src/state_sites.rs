//! Source locations for state-machine diagnosis. Keep this opt-in so ordinary
//! Cargo indexing never collects private fields or rewrites user code.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use syn::spanned::Spanned;
use syn::visit::{self, Visit};
use syn::{Expr, FnArg, GenericArgument, ImplItem, Item, Member, Pat, PathArguments, Stmt, Type};

fn unsupported() -> PyErr {
    PyValueError::new_err(
        "expected a named struct and a plain mutable method with one top-level match on the event argument",
    )
}

fn scalar(ty: &Type) -> Option<String> {
    let Type::Path(path) = ty else { return None };
    let id = path.path.get_ident()?.to_string();
    matches!(
        id.as_str(),
        "bool" | "u8" | "u16" | "u32" | "u64" | "usize" | "i8" | "i16" | "i32" | "i64" | "isize"
    )
    .then_some(id)
}

fn field_type(ty: &Type) -> Option<String> {
    if let Some(name) = scalar(ty) {
        return Some(name);
    }
    let Type::Path(path) = ty else { return None };
    let seg = path.path.segments.last()?;
    if seg.ident != "Option" || path.path.segments.len() != 1 {
        return None;
    }
    let PathArguments::AngleBracketed(args) = &seg.arguments else {
        return None;
    };
    let GenericArgument::Type(inner) = args.args.first()? else {
        return None;
    };
    Some(format!("Option<{}>", scalar(inner)?))
}

type Reference = (String, usize, usize);

fn reference(field: &syn::ExprField) -> Option<Reference> {
    let Member::Named(id) = &field.member else {
        return None;
    };
    if !matches!(&*field.base, Expr::Path(p) if p.path.is_ident("self")) {
        return None;
    }
    let pos = field.span().start();
    Some((id.to_string(), pos.line, pos.column + 1))
}

#[derive(Default)]
struct Accesses {
    reads: Vec<Reference>,
    writes: Vec<Reference>,
}

impl<'ast> Visit<'ast> for Accesses {
    fn visit_item(&mut self, _: &'ast Item) {}
    fn visit_expr_closure(&mut self, _: &'ast syn::ExprClosure) {}

    fn visit_expr_assign(&mut self, expr: &'ast syn::ExprAssign) {
        if let Expr::Field(field) = &*expr.left {
            if let Some(at) = reference(field) {
                self.writes.push(at);
                self.visit_expr(&expr.right);
                return;
            }
        }
        visit::visit_expr_assign(self, expr);
    }

    fn visit_expr_binary(&mut self, expr: &'ast syn::ExprBinary) {
        use syn::BinOp::*;
        if matches!(
            expr.op,
            AddAssign(_)
                | SubAssign(_)
                | MulAssign(_)
                | DivAssign(_)
                | RemAssign(_)
                | BitXorAssign(_)
                | BitAndAssign(_)
                | BitOrAssign(_)
                | ShlAssign(_)
                | ShrAssign(_)
        ) {
            if let Expr::Field(field) = &*expr.left {
                self.writes.extend(reference(field));
            }
        }
        visit::visit_expr_binary(self, expr);
    }

    fn visit_expr_field(&mut self, field: &'ast syn::ExprField) {
        self.reads.extend(reference(field));
        visit::visit_expr_field(self, field);
    }
}

fn parameter(arg: &FnArg) -> Option<&syn::Ident> {
    let FnArg::Typed(arg) = arg else { return None };
    let Pat::Ident(p) = &*arg.pat else {
        return None;
    };
    Some(&p.ident)
}

fn dispatch(method: &syn::ImplItemFn) -> PyResult<(&syn::ExprMatch, &syn::Ident)> {
    let sig = &method.sig;
    let receiver = sig.receiver().ok_or_else(unsupported)?;
    if receiver.reference.is_none()
        || receiver.mutability.is_none()
        || sig.inputs.len() != 3
        || sig.asyncness.is_some()
        || sig.constness.is_some()
        || sig.unsafety.is_some()
        || !sig.generics.params.is_empty()
        || sig.abi.is_some()
    {
        return Err(unsupported());
    }
    let event = parameter(&sig.inputs[1]).ok_or_else(unsupported)?;
    let clock = parameter(&sig.inputs[2]).ok_or_else(unsupported)?;
    let mut matched = method.block.stmts.iter().filter_map(|stmt| match stmt {
        Stmt::Expr(Expr::Match(m), _)
            if matches!(&*m.expr, Expr::Path(p) if p.path.is_ident(event)) => Some(m),
        _ => None,
    });
    let selected = matched.next().ok_or_else(unsupported)?;
    if matched.next().is_some() {
        return Err(unsupported());
    }
    Ok((selected, clock))
}

// A field trace can be useful on arbitrary code. Replacing the state requires a
// much narrower shape. Refuse to discard calls, callbacks or extra statements.
fn local_expr(expr: &Expr, clock: &syn::Ident) -> bool {
    let local = |e: &Expr| local_expr(e, clock);
    match expr {
        Expr::Lit(e) => matches!(e.lit, syn::Lit::Bool(_) | syn::Lit::Int(_)),
        Expr::Path(e) => e.path.is_ident(clock) || e.path.is_ident("None"),
        Expr::Field(e) => reference(e).is_some(),
        Expr::Tuple(e) => e.elems.is_empty(),
        Expr::Paren(e) => local(&e.expr),
        Expr::Unary(e) => local(&e.expr),
        Expr::Binary(e) => local(&e.left) && local(&e.right),
        Expr::Assign(e) => {
            matches!(&*e.left, Expr::Field(f) if reference(f).is_some()) && local(&e.right)
        }
        Expr::Return(e) => e.expr.as_deref().is_some_and(local),
        Expr::Block(e) => e
            .block
            .stmts
            .iter()
            .all(|s| matches!(s, Stmt::Expr(e, _) if local(e))),
        Expr::If(e) => {
            local(&e.cond)
                && e.then_branch
                    .stmts
                    .iter()
                    .all(|s| matches!(s, Stmt::Expr(e, _) if local(e)))
                && e.else_branch.as_ref().map_or(true, |(_, e)| local(e))
        }
        Expr::Call(e) => {
            let Expr::Path(p) = &*e.func else {
                return false;
            };
            (p.path.is_ident("Some")
                || (p.path.segments.len() == 2
                    && p.path.segments[0].ident == "i32"
                    && p.path.segments[1].ident == "from"))
                && e.args.iter().all(local)
        }
        Expr::MethodCall(e) => {
            matches!(
                e.method.to_string().as_str(),
                "unwrap_or" | "unwrap_or_default" | "is_some" | "is_none" | "saturating_sub"
            ) && local(&e.receiver)
                && e.args.iter().all(local)
        }
        _ => false,
    }
}

/// Expose syntax-owned byte ranges, including the result for unknown events.
fn rewrite_sites<'py>(
    py: Python<'py>,
    file: &syn::File,
    device: &syn::ItemStruct,
    method: &syn::ImplItemFn,
    matcher: &syn::ExprMatch,
    clock: &syn::Ident,
) -> Option<Bound<'py, PyDict>> {
    let syn::Fields::Named(fields) = &device.fields else {
        return None;
    };
    let mut defaults = false;
    for attr in &device.attrs {
        if attr.path().is_ident("doc") {
            continue;
        }
        if !attr.path().is_ident("derive") {
            return None;
        }
        let names = attr
            .parse_args_with(
                syn::punctuated::Punctuated::<syn::Ident, syn::Token![,]>::parse_terminated,
            )
            .ok()?;
        for name in names {
            match name.to_string().as_str() {
                "Default" => defaults = true,
                "Debug" | "Clone" | "Copy" => (),
                _ => return None,
            }
        }
    }
    if !defaults
        || fields.named.is_empty()
        || fields.named.iter().any(|f| {
            !matches!(f.vis, syn::Visibility::Inherited)
                || !f.attrs.is_empty()
                || field_type(&f.ty).is_none()
        })
    {
        return None;
    }
    for item in &file.items {
        if let Item::Impl(i) = item {
            if matches!(&*i.self_ty, Type::Path(p) if p.path.is_ident(&device.ident))
                && (i.trait_.is_some()
                    || !i.attrs.is_empty()
                    || i.items.len() != 1
                    || !matches!(&i.items[0], ImplItem::Fn(f) if std::ptr::eq(f, method)))
            {
                return None;
            }
        }
    }
    if method.attrs.iter().any(|a| !a.path().is_ident("doc")) || !matcher.attrs.is_empty() {
        return None;
    }
    let tail = match method.block.stmts.as_slice() {
        [Stmt::Expr(Expr::Match(_), None)] => None,
        [Stmt::Expr(Expr::Match(_), _), Stmt::Expr(last @ Expr::Lit(_), None)] => Some(last),
        _ => return None,
    };
    let (fallback, events) = matcher.arms.split_last()?;
    if !matches!(fallback.pat, Pat::Wild(_))
        || events
            .iter()
            .any(|arm| matches!(arm.pat, Pat::Wild(_)) || !local_expr(&arm.body, clock))
    {
        return None;
    }
    // An empty wildcard falls through to the method's trailing result. A new
    // match returning i32 directly must produce that same result on this arm.
    let default = match &*fallback.body {
        Expr::Tuple(t) if t.elems.is_empty() => tail?,
        Expr::Block(b) if b.block.stmts.is_empty() => tail?,
        e @ Expr::Lit(_) if tail.is_none() => e,
        e @ Expr::Return(r) if matches!(r.expr.as_deref(), Some(Expr::Lit(_))) => e,
        e @ Expr::Macro(m)
            if m.mac.path.is_ident("panic") || m.mac.path.is_ident("unreachable") =>
        {
            e
        }
        _ => return None,
    };
    let span = fields.brace_token.span;
    let out = PyDict::new(py);
    out.set_item("start", span.open().byte_range().end).ok()?;
    out.set_item("end", span.close().byte_range().start).ok()?;
    out.set_item("event", parameter(&method.sig.inputs[1])?.to_string())
        .ok()?;
    let range = default.span().byte_range();
    out.set_item("fallback", (range.start, range.end)).ok()?;
    Some(out)
}

/// Return byte ranges for whole match-arm expressions, never text matches
/// inside comments, string literals or similarly named methods.
#[pyfunction]
pub fn state_sites<'py>(
    py: Python<'py>,
    source: &str,
    owner: &str,
    method: &str,
    line: usize,
) -> PyResult<Bound<'py, PyDict>> {
    let file = syn::parse_file(source).map_err(|e| PyValueError::new_err(e.to_string()))?;
    let fields = PyDict::new(py);
    let mut device = None;
    let mut implementation = None;
    for item in &file.items {
        match item {
            Item::Struct(s) if s.ident == owner => {
                if device.replace(s).is_some() || !s.generics.params.is_empty() {
                    return Err(unsupported());
                }
            }
            Item::Impl(i) if i.trait_.is_none() && i.generics.params.is_empty() => {
                if !matches!(&*i.self_ty, Type::Path(t) if t.path.is_ident(owner)) {
                    continue;
                }
                for member in &i.items {
                    if let ImplItem::Fn(f) = member {
                        if f.sig.ident == method
                            && f.sig.fn_token.span.start().line == line
                            && implementation.replace(f).is_some()
                        {
                            return Err(unsupported());
                        }
                    }
                }
            }
            _ => {}
        }
    }
    let device = device.ok_or_else(unsupported)?;
    for field in &device.fields {
        if field.attrs.iter().any(|a| !a.path().is_ident("doc")) {
            continue;
        }
        if let (Some(name), Some(ty)) = (&field.ident, field_type(&field.ty)) {
            fields.set_item(name.to_string(), (ty, name.span().start().line))?;
        }
    }
    let implementation = implementation.ok_or_else(unsupported)?;
    let (matcher, clock) = dispatch(implementation)?;
    let arms = PyList::empty(py);
    for arm in &matcher.arms {
        if arm.guard.is_some() || !arm.attrs.is_empty() {
            return Err(unsupported());
        }
        if matches!(arm.pat, Pat::Wild(_)) {
            continue;
        }
        let Pat::Lit(syn::ExprLit {
            lit: syn::Lit::Str(event),
            ..
        }) = &arm.pat
        else {
            return Err(unsupported());
        };
        let mut access = Accesses::default();
        access.visit_expr(&arm.body);
        let span = arm.body.span();
        let row = PyDict::new(py);
        row.set_item("event", event.value())?;
        row.set_item("line", arm.pat.span().start().line)?;
        row.set_item("start", span.byte_range().start)?;
        row.set_item("end", span.byte_range().end)?;
        row.set_item("reads", access.reads)?;
        row.set_item("writes", access.writes)?;
        let empty = matches!(&*arm.body, Expr::Tuple(t) if t.elems.is_empty())
            || matches!(&*arm.body, Expr::Block(b) if b.block.stmts.is_empty());
        row.set_item("empty", empty)?;
        arms.append(row)?;
    }
    let result = PyDict::new(py);
    result.set_item("fields", fields)?;
    result.set_item("clock", clock.to_string())?;
    result.set_item("arms", arms)?;
    result.set_item(
        "rewrite",
        rewrite_sites(py, &file, device, implementation, matcher, clock),
    )?;
    Ok(result)
}
