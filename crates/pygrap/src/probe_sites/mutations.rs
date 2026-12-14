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

struct Candidates {
    edits: Vec<Edit>,
    extended: bool,
}

fn self_field(expr: &Expr) -> bool {
    matches!(expr, Expr::Field(f) if matches!(&*f.base, Expr::Path(p) if p.path.is_ident("self")))
}

impl<'ast> Visit<'ast> for Candidates {
    // A nested item has its own scope. Macro token trees are opaque.
    fn visit_item(&mut self, _: &'ast Item) {}
    fn visit_expr_const(&mut self, _: &'ast syn::ExprConst) {}
    fn visit_expr_unsafe(&mut self, _: &'ast syn::ExprUnsafe) {}

    fn visit_expr_unary(&mut self, expr: &'ast syn::ExprUnary) {
        if self.extended && matches!(expr.op, syn::UnOp::Not(_)) {
            self.edits.push(Edit {
                operator: "remove_negation",
                token: expr.op.span(),
                replacement: "",
                expression: expr.span(),
            });
        }
        visit::visit_expr_unary(self, expr);
    }

    fn visit_expr_binary(&mut self, expr: &'ast syn::ExprBinary) {
        let replacement = match expr.op {
            BinOp::Ge(_) => Some(("boundary", ">")),
            BinOp::Gt(_) => Some(("boundary", ">=")),
            BinOp::Le(_) => Some(("boundary", "<")),
            BinOp::Lt(_) => Some(("boundary", "<=")),
            BinOp::Eq(_) if self.extended => Some(("equality", "!=")),
            BinOp::Ne(_) if self.extended => Some(("equality", "==")),
            BinOp::Add(_) if self.extended => Some(("arithmetic", "-")),
            BinOp::Sub(_) if self.extended => Some(("arithmetic", "+")),
            BinOp::Mul(_) if self.extended => Some(("arithmetic", "/")),
            BinOp::Div(_) if self.extended => Some(("arithmetic", "*")),
            _ => None,
        };
        if let Some((operator, replacement)) = replacement {
            self.edits.push(Edit {
                operator,
                token: expr.op.span(),
                replacement,
                expression: expr.span(),
            });
        }
        visit::visit_expr_binary(self, expr);
    }

    fn visit_expr_assign(&mut self, expr: &'ast syn::ExprAssign) {
        if self_field(&expr.left) && expr.attrs.is_empty() {
            self.edits.push(Edit {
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
            if self.extended && call.method == "sort_unstable_by" && call.args.len() == 1 {
                self.edits.push(Edit {
                    operator: "skip_sort",
                    token: call.span(),
                    replacement: "()",
                    expression: call.span(),
                });
            }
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
                self.edits.push(Edit {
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

pub(crate) fn candidates<'py>(
    py: Python<'py>,
    block: &Block,
    extended: bool,
) -> PyResult<Bound<'py, PyList>> {
    let mut edits = Candidates {
        edits: vec![],
        extended,
    };
    edits.visit_block(block);
    let result = PyList::empty(py);
    for edit in edits.edits {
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
