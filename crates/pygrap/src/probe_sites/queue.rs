//! Track a new, explicitly typed VecDeque without following aliases.
//! An unknown use invalidates the entire candidate, even in a dead branch.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use syn::ext::IdentExt;
use syn::spanned::Spanned;
use syn::visit::{self, Visit};
use syn::{Block, Expr, GenericArgument, Pat, PathArguments, Stmt, Type};

fn payload(ty: &Type) -> Option<&'static str> {
    let Type::Path(path) = ty else { return None };
    let mut segments = path.path.segments.iter();
    if path.qself.is_some()
        || segments.next()?.ident != "std"
        || segments.next()?.ident != "collections"
    {
        return None;
    }
    let queue = segments.next()?;
    if queue.ident != "VecDeque" || segments.next().is_some() {
        return None;
    }
    let PathArguments::AngleBracketed(params) = &queue.arguments else {
        return None;
    };
    let GenericArgument::Type(item) = params.args.first()? else {
        return None;
    };
    if params.args.len() != 1 {
        return None;
    }
    if super::field(item) == "&str" {
        return Some("text");
    }
    match super::simple(item)?.as_str() {
        "String" => Some("text"),
        "u8" | "u16" | "u32" | "u64" | "usize" | "i8" | "i16" | "i32" | "i64" | "isize" => {
            Some("number")
        }
        _ => None,
    }
}

struct Uses<'a> {
    name: &'a syn::Ident,
    valid: bool,
    operations: Vec<(String, usize, usize, usize)>,
}

impl<'ast> Visit<'ast> for Uses<'_> {
    fn visit_ident(&mut self, id: &'ast syn::Ident) {
        if id.unraw() == self.name.unraw() {
            self.valid = false;
        }
    }

    fn visit_macro(&mut self, _: &'ast syn::Macro) {
        self.valid = false;
    }

    fn visit_expr_method_call(&mut self, call: &'ast syn::ExprMethodCall) {
        if !matches!(&*call.receiver, Expr::Path(p) if p.path.is_ident(self.name)) {
            return visit::visit_expr_method_call(self, call);
        }
        let method = call.method.to_string();
        match (method.as_str(), call.args.len()) {
            ("push_back" | "push_front", 1) | ("pop_front" | "pop_back", 0) => {
                self.operations.push((
                    method,
                    call.method.span().start().line,
                    call.receiver.span().byte_range().start,
                    call.paren_token.span.close().byte_range().end,
                ));
            }
            ("is_empty" | "len", 0) => {}
            _ => self.valid = false,
        }
        for arg in &call.args {
            self.visit_expr(arg);
        }
    }
}

pub(super) fn candidates<'py>(py: Python<'py>, block: &Block) -> PyResult<Bound<'py, PyList>> {
    let queues = PyList::empty(py);
    for (i, stmt) in block.stmts.iter().enumerate() {
        let Stmt::Local(local) = stmt else { continue };
        let Pat::Type(binding) = &local.pat else {
            continue;
        };
        let Some(kind) = payload(&binding.ty) else {
            continue;
        };
        let Pat::Ident(id) = &*binding.pat else {
            continue;
        };
        let Some(init) = &local.init else { continue };
        let Expr::Call(call) = &*init.expr else {
            continue;
        };
        let Expr::Path(path) = &*call.func else {
            continue;
        };
        let segments: Vec<_> = path
            .path
            .segments
            .iter()
            .map(|s| s.ident.to_string())
            .collect();
        if !local.attrs.is_empty()
            || id.mutability.is_none()
            || id.by_ref.is_some()
            || !call.args.is_empty()
            || path.qself.is_some()
            || segments != ["std", "collections", "VecDeque", "new"]
        {
            continue;
        }
        let mut uses = Uses {
            name: &id.ident,
            valid: true,
            operations: vec![],
        };
        for later in &block.stmts[i + 1..] {
            uses.visit_stmt(later);
        }
        let row = PyDict::new(py);
        row.set_item("name", id.ident.to_string())?;
        row.set_item("payload", kind)?;
        row.set_item("start", local.semi_token.span.byte_range().end)?;
        row.set_item("valid", uses.valid)?;
        row.set_item("operations", uses.operations)?;
        queues.append(row)?;
    }
    Ok(queues)
}
