//! Syntax facts for comparing unsigned builder inputs. Never expand macros or
//! run a build script from the source under review.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use std::collections::HashMap;
use syn::punctuated::Punctuated;
use syn::visit::{self, Visit};
use syn::{BinOp, Expr, FnArg, ImplItem, Item, Lit, Pat, Stmt, Token, Type};

type Constants = HashMap<String, Option<(u64, usize)>>;

fn literal(expr: &Expr) -> Option<u64> {
    let Expr::Lit(value) = expr else { return None };
    let Lit::Int(n) = &value.lit else { return None };
    n.base10_parse().ok()
}

fn constants(items: &[Item]) -> Constants {
    let mut result = Constants::new();
    for item in items {
        if let Item::Const(c) = item {
            let value = literal(&c.expr)
                .filter(|_| c.attrs.iter().all(|a| a.path().is_ident("doc")))
                .map(|v| (v, c.ident.span().start().line));
            result
                .entry(c.ident.to_string())
                .and_modify(|v| *v = None)
                .or_insert(value);
        }
    }
    result
}

// The second field is the declaration line, or zero for a literal.
fn number(expr: &Expr, names: &Constants) -> Option<(u64, usize)> {
    match expr {
        Expr::Path(p) if p.qself.is_none() => *names.get(&p.path.get_ident()?.to_string())?,
        Expr::Paren(p) => number(&p.expr, names),
        Expr::Binary(b) if matches!(b.op, BinOp::Sub(_)) => {
            let (n, line) = number(&b.left, names)?;
            Some((n.checked_sub(literal(&b.right)?)?, line))
        }
        _ => Some((literal(expr)?, 0)),
    }
}

fn variable(expr: &Expr, name: &syn::Ident) -> bool {
    matches!(expr, Expr::Path(p) if p.qself.is_none() && p.path.is_ident(name))
}

type Atom = (&'static str, u64, usize);

fn conjunction(
    expr: &Expr,
    arg: &syn::Ident,
    names: &Constants,
    out: &mut Vec<Atom>,
) -> Option<()> {
    match expr {
        Expr::Paren(p) => return conjunction(&p.expr, arg, names, out),
        Expr::Binary(b) if matches!(b.op, BinOp::And(_)) => {
            conjunction(&b.left, arg, names, out)?;
            return conjunction(&b.right, arg, names, out);
        }
        Expr::Binary(b) if variable(&b.left, arg) => {
            let op = match b.op {
                BinOp::Le(_) => "<=",
                BinOp::Lt(_) => "<",
                BinOp::Ge(_) => ">=",
                BinOp::Gt(_) => ">",
                BinOp::Eq(_) => "==",
                BinOp::Ne(_) => "!=",
                _ => return None,
            };
            let (limit, line) = number(&b.right, names)?;
            out.push((op, limit, line));
        }
        Expr::MethodCall(m)
            if m.method == "is_power_of_two" && m.args.is_empty() && variable(&m.receiver, arg) =>
        {
            out.push(("power_of_two", 0, 0))
        }
        _ => return None,
    }
    Some(())
}

struct Guard {
    argument: String,
    width: String,
    assert_line: usize,
    atoms: Vec<Atom>,
}

fn guard(method: &syn::ImplItemFn, names: &Constants) -> Option<Guard> {
    let sig = &method.sig;
    if sig.inputs.len() != 2
        || sig.receiver().is_none()
        || !method.attrs.iter().all(|a| a.path().is_ident("doc"))
    {
        return None;
    }
    let FnArg::Typed(input) = sig.inputs.last()? else {
        return None;
    };
    let (Pat::Ident(arg), Type::Path(ty)) = (&*input.pat, &*input.ty) else {
        return None;
    };
    let width = ty.path.get_ident()?.to_string();
    if !matches!(width.as_str(), "usize" | "u8" | "u16" | "u32" | "u64") {
        return None;
    }
    let Stmt::Macro(statement) = method.block.stmts.first()? else {
        return None;
    };
    if !statement.attrs.is_empty() || !statement.mac.path.is_ident("assert") {
        return None;
    }
    // A second assertion, helper call or conditional can further restrict
    // the input. Only accept trivial setter bodies after the entry guard.
    for stmt in &method.block.stmts[1..] {
        match stmt {
            Stmt::Expr(Expr::Path(p), None) if p.path.is_ident("self") => {}
            Stmt::Expr(Expr::Assign(a), Some(_))
                if variable(&a.right, &arg.ident)
                    && matches!(&*a.left, Expr::Field(f)
                    if matches!(&*f.base, Expr::Path(p) if p.path.is_ident("self"))) => {}
            _ => return None,
        }
    }
    let args = statement
        .mac
        .parse_body_with(Punctuated::<Expr, Token![,]>::parse_terminated)
        .ok()?;
    let mut atoms = Vec::new();
    conjunction(args.first()?, &arg.ident, names, &mut atoms)?;
    Some(Guard {
        argument: arg.ident.to_string(),
        width,
        assert_line: statement.mac.bang_token.span.start().line,
        atoms,
    })
}

fn builder(expr: &Expr) -> Option<String> {
    let mut receiver = expr;
    while let Expr::MethodCall(call) = receiver {
        receiver = &call.receiver;
    }
    let Expr::Call(call) = receiver else {
        return None;
    };
    let Expr::Path(path) = &*call.func else {
        return None;
    };
    let mut parts = path.path.segments.iter().rev();
    if parts.next()?.ident != "new" || !call.args.is_empty() {
        return None;
    }
    Some(parts.next()?.ident.to_string())
}

struct TestCalls {
    names: Constants,
    calls: Vec<(String, String, String, u64, usize, usize)>,
}

impl<'ast> Visit<'ast> for TestCalls {
    fn visit_item_fn(&mut self, f: &'ast syn::ItemFn) {
        if f.attrs.iter().any(|a| a.path().is_ident("test")) {
            let start = self.calls.len();
            visit::visit_block(self, &f.block);
            for row in &mut self.calls[start..] {
                row.0 = f.sig.ident.to_string();
            }
        }
    }

    fn visit_expr_method_call(&mut self, m: &'ast syn::ExprMethodCall) {
        if let Some(arg) = m.args.first().filter(|_| m.args.len() == 1) {
            if let (Some(owner), Some((value, line))) =
                (builder(&m.receiver), number(arg, &self.names))
            {
                self.calls.push((
                    String::new(),
                    owner,
                    m.method.to_string(),
                    value,
                    m.method.span().start().line,
                    line,
                ));
            }
        }
        visit::visit_expr_method_call(self, m);
    }
}

/// Read top-level inherent method entry assertions and literal calls in Rust tests.
/// A test call is a source reference only, including when it is cfg-gated.
#[pyfunction]
pub fn rust_evidence<'py>(py: Python<'py>, source: &str) -> PyResult<Bound<'py, PyDict>> {
    let file = syn::parse_file(source).map_err(|e| PyValueError::new_err(e.to_string()))?;
    let mut tests = TestCalls {
        names: constants(&file.items),
        calls: vec![],
    };
    let guards = PyList::empty(py);
    for item in &file.items {
        let Item::Impl(block) = item else { continue };
        let Type::Path(ty) = &*block.self_ty else {
            continue;
        };
        let Some(owner) = ty.path.get_ident() else {
            continue;
        };
        if block.trait_.is_some() || !block.attrs.iter().all(|a| a.path().is_ident("doc")) {
            continue;
        }
        for item in &block.items {
            if let ImplItem::Fn(f) = item {
                if let Some(g) = guard(f, &tests.names) {
                    let row = PyDict::new(py);
                    row.set_item("owner", owner.to_string())?;
                    row.set_item("method", f.sig.ident.to_string())?;
                    row.set_item("line", f.sig.fn_token.span.start().line)?;
                    row.set_item("argument", g.argument)?;
                    row.set_item("type", g.width)?;
                    row.set_item("assert_line", g.assert_line)?;
                    row.set_item("atoms", g.atoms)?;
                    guards.append(row)?;
                }
            }
        }
    }
    tests.visit_file(&file);
    let facts = PyDict::new(py);
    facts.set_item("guards", guards)?;
    facts.set_item("test_calls", tests.calls)?;
    Ok(facts)
}
