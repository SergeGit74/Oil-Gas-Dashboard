"""Truth isolation: nothing that cleans, matches, forecasts, detects or displays may reach the truth stores."""
import ast
from pathlib import Path

from deal_finance.settings import PROJECT_ROOT

TRUTH_MODULES = ("deal_finance.synthetic.truth", "deal_finance.evaluation")
ALLOWED_TO_IMPORT = {"deal_finance/synthetic/runner.py"}                        # the writer's one caller
ALLOWED_TO_NAME_THE_FOLDER = {"deal_finance/synthetic/runner.py", "deal_finance/synthetic/truth.py",
                              "deal_finance/evaluation/truth_reader.py"}


def python_files():
    roots = [PROJECT_ROOT / "deal_finance", PROJECT_ROOT / "pages", PROJECT_ROOT / "jobs"]
    files = [p for r in roots if r.exists() for p in r.rglob("*.py")]
    files += [PROJECT_ROOT / n for n in ("app.py", "finance_store.py", "storage.py", "live_mode.py") if (PROJECT_ROOT / n).exists()]
    return files


def rel(p: Path) -> str:
    return p.relative_to(PROJECT_ROOT).as_posix()


def imports_of(path: Path) -> set:
    names = set()
    for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(n, ast.Import):
            names |= {a.name for a in n.names}
        elif isinstance(n, ast.ImportFrom) and n.module:
            names.add(n.module)
            names |= {f"{n.module}.{a.name}" for a in n.names}
    return names


def test_only_the_runner_imports_the_truth_writer_or_the_evaluation_package():
    offenders = []
    for p in python_files():
        r = rel(p)
        if r in ALLOWED_TO_IMPORT or r.startswith("deal_finance/evaluation/"):
            continue
        if any(i == m or i.startswith(m + ".") for i in imports_of(p) for m in TRUTH_MODULES):
            offenders.append(r)
    assert offenders == []


def names_the_folder(path: Path) -> bool:
    """True if a string literal is the truth folder name or a path inside it (the word in a docstring or a table name such
    as mess_truth is not a reference to the folder)."""
    for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and (n.value == "_truth" or "/_truth" in n.value
                                                                         or n.value.startswith("_truth/")):
            return True
    return False


def test_nothing_else_names_the_truth_folder():
    offenders = [rel(p) for p in python_files() if rel(p) not in ALLOWED_TO_NAME_THE_FOLDER
                 and not rel(p).startswith("deal_finance/evaluation/") and names_the_folder(p)]
    assert offenders == []
    assert names_the_folder(PROJECT_ROOT / "deal_finance/synthetic/runner.py")      # the check itself can see the real reference


def test_the_writer_has_no_read_functions():
    tree = ast.parse((PROJECT_ROOT / "deal_finance/synthetic/truth.py").read_text(encoding="utf-8"))
    names = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    assert not {n for n in names if n.startswith(("read", "load", "get"))}


def test_the_reader_is_standalone_it_imports_nothing_from_the_generator_or_cleaners():
    imports = imports_of(PROJECT_ROOT / "deal_finance/evaluation/truth_reader.py")
    assert not {i for i in imports if i.startswith("deal_finance")}


def test_the_generator_modules_never_import_evaluation():
    for name in ("lifecycle", "world", "mess", "market", "documents", "spec", "scenarios", "tables", "profiler"):
        assert not any(i.startswith("deal_finance.evaluation") for i in imports_of(PROJECT_ROOT / f"deal_finance/synthetic/{name}.py"))


def test_the_dashboard_reader_and_store_do_not_touch_synthetic_internals():
    for name in ("finance_store.py", "deal_finance/assumptions/dashboard_reader.py", "deal_finance/registry/registry.py"):
        imports = imports_of(PROJECT_ROOT / name)
        assert not {i for i in imports if i.startswith("deal_finance.synthetic") or i.startswith("deal_finance.evaluation")}
