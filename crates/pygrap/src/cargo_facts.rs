//! Syntax candidates for Cargo change impact. No compiler, build script or
//! test discovery process runs during planning. Dynamic paths are checked later.
use crate::probe_sites::mutations;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use syn::ext::IdentExt;
use syn::spanned::Spanned;
use syn::visit::{self, Visit};
use syn::{Block, Expr, ImplItem, Item, Signature, Type, UseTree};

fn name(id: &syn::Ident) -> String {
    id.unraw().to_string()
}

fn imports(tree: &UseTree, path: &mut Vec<String>, out: &mut Vec<(String, Vec<String>)>) {
    match tree {
        UseTree::Path(p) => {
            path.push(name(&p.ident));
            imports(&p.tree, path, out);
            path.pop();
        }
        UseTree::Group(g) => {
            for item in &g.items {
                imports(item, path, out);
            }
        }
        UseTree::Name(_) | UseTree::Rename(_) => {
            let (id, alias) = match tree {
                UseTree::Name(n) => (&n.ident, &n.ident),
                UseTree::Rename(r) => (&r.ident, &r.rename),
                _ => unreachable!(),
            };
            let mut target = path.clone();
            if id != "self" {
                target.push(name(id));
            }
            if let Some(last) = target.last() {
                let key = if alias == "self" {
                    last.clone()
                } else {
                    name(alias)
                };
                out.push((key, target));
            }
        }
        UseTree::Glob(_) => {}
    }
}

#[derive(Default)]
struct Calls(Vec<(Vec<String>, usize)>);

impl<'ast> Visit<'ast> for Calls {
    fn visit_item(&mut self, _: &'ast Item) {}

    fn visit_expr_call(&mut self, call: &'ast syn::ExprCall) {
        if let Expr::Path(p) = &*call.func {
            if p.qself.is_none() && p.path.leading_colon.is_none() {
                self.0.push((
                    p.path.segments.iter().map(|s| name(&s.ident)).collect(),
                    p.span().start().line,
                ));
            }
        }
        visit::visit_expr_call(self, call);
    }
}

fn function(
    rows: &Bound<'_, PyList>,
    owner: Option<&str>,
    start: proc_macro2::Span,
    sig: &Signature,
    block: &Block,
) -> PyResult<()> {
    let py = rows.py();
    let mut calls = Calls::default();
    calls.visit_block(block);
    let row = PyDict::new(py);
    let key = match owner {
        Some(ty) => format!("{ty}::{}", name(&sig.ident)),
        None => name(&sig.ident),
    };
    row.set_item("name", key)?;
    row.set_item("line", sig.fn_token.span.start().line)?;
    row.set_item("start", start.byte_range().start)?;
    row.set_item("entry", block.brace_token.span.open().byte_range().end)?;
    row.set_item("exit", block.brace_token.span.close().byte_range().start)?;
    row.set_item("end_line", block.brace_token.span.close().start().line)?;
    row.set_item("calls", calls.0)?;
    let editable = sig.constness.is_none()
        && sig.asyncness.is_none()
        && sig.unsafety.is_none()
        && sig.abi.is_none();
    row.set_item("editable", editable)?;
    if editable {
        row.set_item("edits", mutations::candidates(py, block, true)?)?;
    }
    rows.append(row)
}

fn is_assertion(call: &syn::Macro) -> bool {
    call.path.segments.last().is_some_and(|id| {
        matches!(
            name(&id.ident).as_str(),
            "assert"
                | "assert_eq"
                | "assert_ne"
                | "debug_assert"
                | "debug_assert_eq"
                | "debug_assert_ne"
        )
    })
}

#[derive(Default)]
struct Assertions(Vec<(usize, usize)>);

impl<'ast> Visit<'ast> for Assertions {
    fn visit_item(&mut self, _: &'ast Item) {}

    fn visit_macro(&mut self, call: &'ast syn::Macro) {
        if is_assertion(call) {
            let position = call.path.span().start();
            self.0.push((position.line, position.column + 1));
        }
    }
}

// Only whole statements can be removed from a candidate. In particular, do
// not treat an assertion embedded in a larger expression as a statement.
#[derive(Default)]
struct Statements(Vec<(usize, usize, usize, usize)>);

impl<'ast> Visit<'ast> for Statements {
    fn visit_item(&mut self, _: &'ast Item) {}

    fn visit_stmt(&mut self, stmt: &'ast syn::Stmt) {
        let call = match stmt {
            syn::Stmt::Macro(m) => Some(&m.mac),
            syn::Stmt::Expr(Expr::Macro(m), _) => Some(&m.mac),
            _ => None,
        };
        if let Some(call) = call.filter(|m| is_assertion(m)) {
            let pos = call.path.span().start();
            let bytes = stmt.span().byte_range();
            self.0
                .push((pos.line, pos.column + 1, bytes.start, bytes.end));
        }
        visit::visit_stmt(self, stmt);
    }
}

fn layout(
    items: &[Item],
    prefix: &str,
    cases: &Bound<'_, PyList>,
    scopes: &Bound<'_, PyList>,
) -> PyResult<()> {
    for item in items {
        match item {
            Item::Mod(m) => {
                if let Some((braces, nested)) = &m.content {
                    let scope = format!("{prefix}{}::", name(&m.ident));
                    scopes.append((&scope, braces.span.close().byte_range().start))?;
                    layout(nested, &scope, cases, scopes)?;
                }
            }
            Item::Fn(f) if f.attrs.iter().any(|a| a.path().is_ident("test")) => {
                let sig = &f.sig;
                let plain = sig.asyncness.is_none()
                    && sig.unsafety.is_none()
                    && sig.constness.is_none()
                    && sig.abi.is_none()
                    && sig.inputs.is_empty()
                    && sig.generics.params.is_empty()
                    && matches!(sig.output, syn::ReturnType::Default)
                    && f.attrs
                        .iter()
                        .all(|a| a.path().is_ident("test") || a.path().is_ident("doc"));
                let mut statements = Statements::default();
                statements.visit_block(&f.block);
                let row = PyDict::new(cases.py());
                row.set_item("name", name(&sig.ident))?;
                row.set_item("scope", prefix)?;
                row.set_item("line", sig.fn_token.span.start().line)?;
                row.set_item("start", sig.fn_token.span.byte_range().start)?;
                row.set_item("body", sig.ident.span().byte_range().end)?;
                row.set_item("end", f.block.brace_token.span.close().byte_range().end)?;
                row.set_item("plain", plain)?;
                row.set_item("statements", statements.0)?;
                cases.append(row)?;
            }
            _ => {}
        }
    }
    Ok(())
}

/// Locations for generating sibling tests without changing cargo_facts' test tuples.
#[pyfunction]
pub fn cargo_test_layout<'py>(py: Python<'py>, source: &str) -> PyResult<Bound<'py, PyDict>> {
    let file =
        syn::parse_str::<syn::File>(source).map_err(|e| PyValueError::new_err(e.to_string()))?;
    let result = PyDict::new(py);
    let cases = PyList::empty(py);
    let scopes = PyList::empty(py);
    scopes.append(("", source.len()))?;
    layout(&file.items, "", &cases, &scopes)?;
    result.set_item("cases", cases)?;
    result.set_item("scopes", scopes)?;
    Ok(result)
}

fn tests(items: &[Item], prefix: &str, out: &Bound<'_, PyList>) -> PyResult<()> {
    for item in items {
        match item {
            Item::Mod(m) => {
                if let Some((_, nested)) = &m.content {
                    tests(nested, &format!("{prefix}{}::", name(&m.ident)), out)?;
                }
            }
            Item::Fn(f) if f.attrs.iter().any(|a| a.path().is_ident("test")) => {
                let mut assertions = Assertions::default();
                assertions.visit_block(&f.block);
                out.append((
                    format!("{prefix}{}", name(&f.sig.ident)),
                    f.sig.fn_token.span.start().line,
                    f.block.brace_token.span.close().start().line,
                    assertions.0,
                ))?;
            }
            _ => {}
        }
    }
    Ok(())
}

#[pyfunction]
pub fn cargo_facts<'py>(py: Python<'py>, source: &str) -> PyResult<Bound<'py, PyDict>> {
    let file =
        syn::parse_str::<syn::File>(source).map_err(|e| PyValueError::new_err(e.to_string()))?;
    let result = PyDict::new(py);
    let rows = PyList::empty(py);
    let cases = PyList::empty(py);
    let mut aliases = Vec::new();
    let mut modules = Vec::new();
    for item in &file.items {
        match item {
            Item::Mod(m)
                if m.content.is_none() && !m.attrs.iter().any(|a| a.path().is_ident("path")) =>
            {
                modules.push(name(&m.ident));
            }
            Item::Use(u) if u.leading_colon.is_none() => {
                imports(&u.tree, &mut Vec::new(), &mut aliases);
            }
            Item::Fn(f) if !f.attrs.iter().any(|a| a.path().is_ident("test")) => {
                function(&rows, None, f.span(), &f.sig, &f.block)?;
            }
            Item::Impl(i) if i.trait_.is_none() => {
                let Type::Path(ty) = &*i.self_ty else {
                    continue;
                };
                let Some(owner) = ty.path.get_ident() else {
                    continue;
                };
                for member in &i.items {
                    if let ImplItem::Fn(f) = member {
                        function(&rows, Some(&name(owner)), f.span(), &f.sig, &f.block)?;
                    }
                }
            }
            _ => {}
        }
    }
    tests(&file.items, "", &cases)?;
    result.set_item("imports", aliases)?;
    result.set_item("modules", modules)?;
    result.set_item("functions", rows)?;
    result.set_item("tests", cases)?;
    Ok(result)
}
