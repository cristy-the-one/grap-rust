//! First-order edits on Rust syntax. Record the enclosing expression separately
//! so an execution can distinguish a surviving change from an untaken branch.
use proc_macro2::Span;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use syn::spanned::Spanned;
use syn::visit::{self, Visit};
use syn::{BinOp, Block, Expr, Item};

struct Edit {
    operator: &'static str,
    token: Span,
    replacement: &'static str,
    expression: Span,
}

#[derive(Default)]
struct Candidates(Vec<Edit>);

fn self_field(expr: &Expr) -> bool {
    matches!(expr, Expr::Field(f) if matches!(&*f.base, Expr::Path(p) if p.path.is_ident("self")))
}

impl<'ast> Visit<'ast> for Candidates {
    // A nested item has its own scope. Macro token trees are opaque.
    fn visit_item(&mut self, _: &'ast Item) {}
    fn visit_expr_const(&mut self, _: &'ast syn::ExprConst) {}
    fn visit_expr_unsafe(&mut self, _: &'ast syn::ExprUnsafe) {}

    fn visit_expr_binary(&mut self, expr: &'ast syn::ExprBinary) {
        let replacement = match expr.op {
            BinOp::Ge(_) => Some(">"),
            BinOp::Gt(_) => Some(">="),
            BinOp::Le(_) => Some("<"),
            BinOp::Lt(_) => Some("<="),
            _ => None,
        };
        if let Some(replacement) = replacement {
            self.0.push(Edit {
                operator: "boundary",
                token: expr.op.span(),
                replacement,
                expression: expr.span(),
            });
        }
        visit::visit_expr_binary(self, expr);
    }

    fn visit_expr_assign(&mut self, expr: &'ast syn::ExprAssign) {
        if self_field(&expr.left) && expr.attrs.is_empty() {
            self.0.push(Edit {
                operator: "skip_write",
                token: expr.span(),
                replacement: "()",
                expression: expr.span(),
            });
        }
        visit::visit_expr_assign(self, expr);
    }

    fn visit_expr_method_call(&mut self, call: &'ast syn::ExprMethodCall) {
        let field = self_field(&call.receiver);
        let local = matches!(&*call.receiver, Expr::Path(p) if p.path.get_ident().is_some());
        if (field || local) && call.attrs.is_empty() && call.turbofish.is_none() {
            let alternative = match (call.method.to_string().as_str(), call.args.len()) {
                ("is_some", 0) if field => Some(("invert_guard", "is_none")),
                ("is_none", 0) if field => Some(("invert_guard", "is_some")),
                ("push_front", 1) => Some(("queue_end", "push_back")),
                ("push_back", 1) => Some(("queue_end", "push_front")),
                ("pop_front", 0) => Some(("queue_end", "pop_back")),
                ("pop_back", 0) => Some(("queue_end", "pop_front")),
                _ => None,
            };
            if let Some((operator, replacement)) = alternative {
                self.0.push(Edit {
                    operator,
                    token: call.method.span(),
                    replacement,
                    expression: call.span(),
                });
            }
        }
        visit::visit_expr_method_call(self, call);
    }
}

pub(super) fn candidates<'py>(py: Python<'py>, block: &Block) -> PyResult<Bound<'py, PyList>> {
    let mut edits = Candidates::default();
    edits.visit_block(block);
    let result = PyList::empty(py);
    for edit in edits.0 {
        let row = PyDict::new(py);
        let token = edit.token.byte_range();
        let expression = edit.expression.byte_range();
        row.set_item("operator", edit.operator)?;
        row.set_item("line", edit.token.start().line)?;
        row.set_item("start", token.start)?;
        row.set_item("end", token.end)?;
        row.set_item("replacement", edit.replacement)?;
        row.set_item("expression", (expression.start, expression.end))?;
        result.append(row)?;
    }
    Ok(result)
}
