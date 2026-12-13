//! Byte offsets for additive edits to a Rust binary. No type resolution,
//! macro expansion, building or execution of the inspected file.
mod queue;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use syn::spanned::Spanned;
use syn::visit::Visit;
use syn::{Attribute, Block, FnArg, ImplItem, Item, Pat, ReturnType, Signature, Type};

fn simple(ty: &Type) -> Option<String> {
    let Type::Path(path) = ty else { return None };
    path.path.get_ident().map(ToString::to_string)
}

fn field(ty: &Type) -> &'static str {
    match ty {
        Type::Reference(r)
            if r.mutability.is_none() && simple(&r.elem).as_deref() == Some("str") =>
        {
            "&str"
        }
        Type::Tuple(t) if t.elems.is_empty() => "()",
        _ => match simple(ty).as_deref() {
            Some("bool") => "bool",
            Some("u64") => "u64",
            Some("u8" | "u16" | "u32" | "usize") => "unsigned",
            _ => "unsupported",
        },
    }
}

fn plain(attrs: &[Attribute]) -> bool {
    attrs.iter().all(|a| {
        matches!(a.style, syn::AttrStyle::Outer)
            && [
                "doc", "inline", "allow", "warn", "deny", "forbid", "must_use",
            ]
            .iter()
            .any(|name| a.path().is_ident(name))
    })
}

// Wrapping the body to sample its result must not miss early returns.
// Macros can contain control flow invisible to syn.
#[derive(Default)]
struct Escape(bool);

impl<'ast> Visit<'ast> for Escape {
    fn visit_expr_return(&mut self, _: &'ast syn::ExprReturn) {
        self.0 = true;
    }
    fn visit_expr_try(&mut self, _: &'ast syn::ExprTry) {
        self.0 = true;
    }
    fn visit_macro(&mut self, _: &'ast syn::Macro) {
        self.0 = true;
    }
}

struct Scope {
    owner: Option<String>,
    line: Option<usize>,
    plain: bool,
}

impl Scope {
    fn append(
        &self,
        sites: &Bound<'_, PyList>,
        line: usize,
        attrs: &[Attribute],
        sig: &Signature,
        block: &Block,
    ) -> PyResult<()> {
        let py = sites.py();
        let row = PyDict::new(py);
        row.set_item("owner", &self.owner)?;
        row.set_item("impl_line", self.line)?;
        row.set_item("start_line", line)?;
        row.set_item(
            "attr_line",
            attrs
                .iter()
                .find(|a| !a.path().is_ident("doc"))
                .map(|a| a.span().start().line),
        )?;
        row.set_item("line", sig.fn_token.span.start().line)?;
        row.set_item("name", sig.ident.to_string().trim_start_matches("r#"))?;
        let parameters = PyDict::new(py);
        let mut supported = self.plain
            && plain(attrs)
            && sig.asyncness.is_none()
            && sig.constness.is_none()
            && sig.unsafety.is_none()
            && sig.abi.is_none()
            && sig.variadic.is_none()
            && sig.generics.params.is_empty();
        for arg in &sig.inputs {
            if let FnArg::Typed(binding) = arg {
                if let Pat::Ident(id) = &*binding.pat {
                    if id.by_ref.is_none()
                        && id.subpat.is_none()
                        && binding.attrs.is_empty()
                        && id.mutability.is_none()
                    {
                        parameters.set_item(id.ident.to_string(), field(&binding.ty))?;
                        continue;
                    }
                }
                supported = false;
            }
        }
        let result = match &sig.output {
            ReturnType::Default => "()",
            ReturnType::Type(_, ty) => field(ty),
        };
        let mut escape = Escape::default();
        if result != "()" {
            escape.visit_block(block);
        }
        row.set_item("plain", supported)?;
        row.set_item("parameters", parameters)?;
        row.set_item("result", result)?;
        row.set_item("may_escape", escape.0)?;
        row.set_item("queues", queue::candidates(py, block)?)?;
        row.set_item("entry", block.brace_token.span.open().byte_range().end)?;
        row.set_item("exit", block.brace_token.span.close().byte_range().start)?;
        sites.append(row)
    }
}

/// Locate top-level functions and inherent methods in UTF-8 source.
#[pyfunction]
pub fn probe_sites<'py>(py: Python<'py>, source: &str) -> PyResult<Bound<'py, PyList>> {
    // parse_file strips shebangs and BOMs, invalidating byte positions.
    let file =
        syn::parse_str::<syn::File>(source).map_err(|e| PyValueError::new_err(e.to_string()))?;
    let sites = PyList::empty(py);
    let supported = file.attrs.iter().all(|a| {
        ["doc", "allow", "warn", "deny", "forbid"]
            .iter()
            .any(|name| a.path().is_ident(name))
    });
    let root = Scope {
        owner: None,
        line: None,
        plain: supported,
    };
    for item in &file.items {
        match item {
            Item::Fn(f) => {
                root.append(&sites, f.span().start().line, &f.attrs, &f.sig, &f.block)?
            }
            Item::Impl(i) if i.trait_.is_none() => {
                let Type::Path(ty) = &*i.self_ty else {
                    continue;
                };
                let scope = Scope {
                    owner: ty.path.segments.last().map(|s| s.ident.to_string()),
                    line: Some(i.span().start().line),
                    plain: supported
                        && plain(&i.attrs)
                        && i.generics.params.is_empty()
                        && ty.path.get_ident().is_some()
                        && ty.qself.is_none(),
                };
                for member in &i.items {
                    if let ImplItem::Fn(f) = member {
                        scope.append(&sites, f.span().start().line, &f.attrs, &f.sig, &f.block)?;
                    }
                }
            }
            _ => {}
        }
    }
    Ok(sites)
}
