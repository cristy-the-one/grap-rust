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
    for field in &device.ok_or_else(unsupported)?.fields {
        if field.attrs.iter().any(|a| !a.path().is_ident("doc")) {
            continue;
        }
        if let (Some(name), Some(ty)) = (&field.ident, field_type(&field.ty)) {
            fields.set_item(name.to_string(), (ty, name.span().start().line))?;
        }
    }
    let (matcher, clock) = dispatch(implementation.ok_or_else(unsupported)?)?;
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
    Ok(result)
}
