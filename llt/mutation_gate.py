import ast


def sample_ast_mutants(source: str, max_count: int = 4) -> list[dict]:
    if source is None or not isinstance(source, str):
        return []
    if not isinstance(max_count, int) or isinstance(max_count, bool) or max_count < 1:
        return []
    if not source or not source.strip():
        return []
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    out: list[dict] = []
    visited: set[str] = set()

    def visit(node: ast.AST) -> None:
        if len(out) >= max_count:
            return
        kind: str | None = None
        rendered: str | None = None

        if isinstance(node, ast.Compare) and len(node.ops) == 1 and len(node.comparators) == 1:
            flipped = _flip_compare(node.ops[0])
            if flipped is not None:
                kind = "compare"
                original_ops = node.ops
                node.ops = [flipped]
                rendered = ast.unparse(tree) + "\n"
                node.ops = original_ops

        elif isinstance(node, ast.BoolOp):
            kind = "boolop"
            original_op = node.op
            node.op = ast.Or() if isinstance(original_op, ast.And) else ast.And()
            rendered = ast.unparse(tree) + "\n"
            node.op = original_op

        elif isinstance(node, ast.Return):
            value = node.value
            new_value = None
            if value is None:
                kind = None
            elif isinstance(value, ast.Constant):
                if value.value is None:
                    kind = None
                elif isinstance(value.value, bool):
                    kind = "return_bool"
                    new_value = ast.Constant(value=not value.value)
                elif isinstance(value.value, int) and not isinstance(value.value, bool):
                    kind = "return_int"
                    new_value = ast.Constant(value=value.value + 1)
                else:
                    kind = "return_none"
                    new_value = ast.Constant(value=None)
            else:
                kind = "return_none"
                new_value = ast.Constant(value=None)
            if kind is not None:
                original_value = node.value
                node.value = new_value
                rendered = ast.unparse(tree) + "\n"
                node.value = original_value

        if kind is not None and rendered is not None:
            if rendered not in visited:
                visited.add(rendered)
                out.append({
                    "kind": kind,
                    "line": int(node.lineno),
                    "source": rendered,
                })

        for child in ast.iter_child_nodes(node):
            visit(child)
            if len(out) >= max_count:
                return

    visit(tree)
    return out


def _flip_compare(op: object) -> object:
    if isinstance(op, ast.Eq):
        return ast.NotEq()
    if isinstance(op, ast.NotEq):
        return ast.Eq()
    if isinstance(op, ast.Lt):
        return ast.GtE()
    if isinstance(op, ast.GtE):
        return ast.Lt()
    if isinstance(op, ast.Gt):
        return ast.LtE()
    if isinstance(op, ast.LtE):
        return ast.Gt()
    return None
