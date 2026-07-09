"""Self-check for _resolve_import path resolution. Run: python3 test_resolve_import.py"""

from repomap_server import _resolve_import

# Minimal fake index: only the keys matter (values unused by _resolve_import).
INDEX = {
    "src/app/app.routes.ts": [],
    "src/app/app.ts": [],
    "src/app/feature/add-blog/add-blog-page.ts": [],
    "src/app/core/http/index.ts": [],
    "src/app/core/auth/guard.ts": [],
    "bff/src/lib/session.ts": [],
    "src/app/widget.tsx": [],
}


def check():
    r = _resolve_import  # (referencer, spec, index)

    # sibling / nested relative, extension inferred
    assert r("src/app/app.routes.ts", "./app", INDEX) == "src/app/app.ts"
    assert (
        r("src/app/app.routes.ts", "./feature/add-blog/add-blog-page", INDEX)
        == "src/app/feature/add-blog/add-blog-page.ts"
    )
    # directory import falls back to index.ts
    assert r("src/app/app.config.ts", "./core/http", INDEX) == "src/app/core/http/index.ts"
    # parent-dir traversal
    assert r("bff/src/functions/auth.ts", "../lib/session", INDEX) == "bff/src/lib/session.ts"
    # .tsx resolution
    assert r("src/app/app.ts", "./widget", INDEX) == "src/app/widget.tsx"
    # spec that already carries its extension
    assert r("src/app/app.ts", "./app.ts", INDEX) == "src/app/app.ts"
    # bare package specifier -> not a repo file
    assert r("src/app/app.ts", "@angular/core", INDEX) is None
    assert r("src/app/app.ts", "rxjs", INDEX) is None
    # relative but unresolvable
    assert r("src/app/app.ts", "./does-not-exist", INDEX) is None

    print("ok: _resolve_import passed all cases")


if __name__ == "__main__":
    check()
