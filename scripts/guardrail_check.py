#!/usr/bin/env python3
"""3-layer static analysis engine for embedded register isolation.

Layers:
  - hal    : include/hal.h, include/hal_*.h, target/**
             Full MCU MMIO register access permitted.
  - driver : src/maqueen_v3.c, src/matrix_tof.c, include/maqueen_v3.h,
             include/matrix_tof.h, src/drivers/**, include/drivers/**,
             src/drv_*.c, include/drv_*.h
             May call hal.h bus/GPIO/init/timing APIs; NO MMIO, NO volatile,
             NO inline asm, NO int<->ptr casts, NO pointer-punning unions,
             NO local extern declarations, NO platform #ifdefs.
  - app    : All other src/** and include/** files (fail-safe default).
             All driver restrictions PLUS cannot reference any hal_*/HAL_*
             symbol outside APP_ALLOWED_HAL (pure timing APIs).

Stages:
  1. Lexical & preprocessor check (comment/string-stripped source)
  2. Clang JSON AST semantic check (stateful file/line tracking)
  3. Compiled object symbol table check via nm (mode=full only, app .c files)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent

ALLOWED_SYSTEM_INCLUDES: Set[str] = {
    "float.h",
    "inttypes.h",
    "iso646.h",
    "limits.h",
    "math.h",
    "stdalign.h",
    "stdarg.h",
    "stdbool.h",
    "stddef.h",
    "stdint.h",
    "string.h",
}

APP_ALLOWED_HAL: Set[str] = {
    "hal_delay_ms",
    "hal_delay_us",
    "hal_millis",
    "hal_micros",
}

FORBIDDEN_PLATFORM_MACRO_RE = re.compile(
    r"\b(SIM|NRF52\w*|__arm__\w*|__thumb__\w*|__ARM_ARCH\w*|__APPLE__|__linux__|_WIN32)\b"
)

FORBIDDEN_TOKEN_RE = re.compile(
    r"\b(volatile|__volatile|__volatile__|asm|__asm|__asm__)\b"
)

FORBIDDEN_HW_PRAGMA_RE = re.compile(
    r"^#\s*pragma\s+(?:section|location|weak|clang\s+section)\b"
)

FORBIDDEN_HW_ATTR_RE = re.compile(
    r"\b__attribute__\s*\(\s*\([^)]*\b(?:section|interrupt|naked|isr)\b"
)

VOLATILE_QUAL_RE = re.compile(r"\bvolatile\b")


def find_tool(name: str) -> str:
    clt = Path(f"/Library/Developer/CommandLineTools/usr/bin/{name}")
    if clt.is_file() and os.access(clt, os.X_OK):
        return str(clt)
    found = shutil.which(name)
    if not found:
        raise RuntimeError(f"Required tool not found: {name}")
    return found


def clang_sysroot_flags() -> List[str]:
    sdk = Path("/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk")
    if sdk.is_dir():
        return ["-isysroot", str(sdk)]
    return []


def classify_path(rel_posix_path: str) -> str:
    p = rel_posix_path.replace("\\", "/").lstrip("./")
    if p == "include/hal.h" or (p.startswith("include/hal_") and p.endswith(".h")):
        return "hal"
    if p.startswith("target/"):
        return "hal"

    driver_exact = {
        "src/maqueen_v3.c",
        "src/matrix_tof.c",
        "include/maqueen_v3.h",
        "include/matrix_tof.h",
    }
    if p in driver_exact:
        return "driver"
    if p.startswith("src/drivers/") or p.startswith("include/drivers/"):
        return "driver"
    if (p.startswith("src/drv_") and p.endswith(".c")) or (
        p.startswith("include/drv_") and p.endswith(".h")
    ):
        return "driver"
    return "app"


def strip_comments_and_strings(source: str) -> str:
    """Replace C comments and string/char literal bodies with spaces, preserving newlines."""
    out: List[str] = []
    n = len(source)
    i = 0
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""

        # Block comment /* ... */
        if ch == "/" and nxt == "*":
            out.append("  ")
            i += 2
            while i < n:
                if source[i] == "*" and i + 1 < n and source[i + 1] == "/":
                    out.append("  ")
                    i += 2
                    break
                out.append("\n" if source[i] == "\n" else " ")
                i += 1
            continue

        # Line comment // ...
        if ch == "/" and nxt == "/":
            out.append("  ")
            i += 2
            while i < n and source[i] != "\n":
                out.append(" ")
                i += 1
            continue

        # String or char literal
        if ch in ('"', "'"):
            quote = ch
            # Keep quotes for #include "..." matching while blanking interior unless on #include line
            out.append(quote)
            i += 1
            while i < n:
                c = source[i]
                if c == "\\" and i + 1 < n:
                    nxt_c = source[i + 1]
                    out.append(" ")
                    out.append("\n" if nxt_c == "\n" else " ")
                    i += 2
                    continue
                if c == quote:
                    out.append(quote)
                    i += 1
                    break
                out.append("\n" if c == "\n" else " ")
                i += 1
            continue

        out.append(ch)
        i += 1
    return "".join(out)


def _strip_comments_only(source: str) -> str:
    """Strip C comments while preserving string literals (for #include header inspection)."""
    out: List[str] = []
    n = len(source)
    i = 0
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""

        if ch == "/" and nxt == "*":
            out.append("  ")
            i += 2
            while i < n:
                if source[i] == "*" and i + 1 < n and source[i + 1] == "/":
                    out.append("  ")
                    i += 2
                    break
                out.append("\n" if source[i] == "\n" else " ")
                i += 1
            continue

        if ch == "/" and nxt == "/":
            out.append("  ")
            i += 2
            while i < n and source[i] != "\n":
                out.append(" ")
                i += 1
            continue

        if ch in ('"', "'"):
            quote = ch
            out.append(quote)
            i += 1
            while i < n:
                c = source[i]
                out.append(c)
                if c == "\\" and i + 1 < n:
                    out.append(source[i + 1])
                    i += 2
                    continue
                i += 1
                if c == quote:
                    break
            continue

        out.append(ch)
        i += 1
    return "".join(out)


def _logical_lines(text: str) -> List[Tuple[int, str]]:
    """Collapse backslash-newline continuations while retaining starting 1-based line numbers."""
    raw_lines = text.splitlines()
    result: List[Tuple[int, str]] = []
    idx = 0
    while idx < len(raw_lines):
        start_no = idx + 1
        buf = raw_lines[idx]
        while buf.endswith("\\") and idx + 1 < len(raw_lines):
            buf = buf[:-1] + " " + raw_lines[idx + 1]
            idx += 1
        result.append((start_no, buf))
        idx += 1
    return result


def check_lexical_and_preprocessor(root: Path, rel_path: str) -> List[str]:
    violations: List[str] = []
    abs_path = root / rel_path
    source = abs_path.read_text(encoding="utf-8", errors="replace")

    no_comments = _strip_comments_only(source)
    stripped = strip_comments_and_strings(source)

    # Preprocessor directives (with string literals intact for #include)
    for line_no, line in _logical_lines(no_comments):
        s = line.lstrip()
        if not s.startswith("#"):
            continue
        if re.match(r"^#\s*pragma\b", s):
            if FORBIDDEN_HW_PRAGMA_RE.match(s):
                violations.append(
                    f"{rel_path}:{line_no}: [lex] hardware/linker '#pragma' is forbidden outside HAL"
                )
            continue

        m_cond = re.match(r"^#\s*(?:ifdef|ifndef|if|elif)\b(.*)$", s)
        if m_cond:
            expr = m_cond.group(1)
            m_plat = FORBIDDEN_PLATFORM_MACRO_RE.search(expr)
            if m_plat:
                violations.append(
                    f"{rel_path}:{line_no}: [lex] platform conditional '#if ... {m_plat.group(1)}' is forbidden outside HAL"
                )
            continue

        m_sys_inc = re.match(r'^#\s*include\s*<([^>]+)>', s)
        if m_sys_inc:
            hdr = m_sys_inc.group(1).strip()
            if hdr not in ALLOWED_SYSTEM_INCLUDES:
                violations.append(
                    f"{rel_path}:{line_no}: [lex] non-freestanding system include '<{hdr}>' is forbidden outside HAL"
                )
            continue

        m_loc_inc = re.match(r'^#\s*include\s*"([^"]+)"', s)
        if m_loc_inc:
            hdr = m_loc_inc.group(1).strip()
            if hdr.startswith("/") or ".." in hdr.split("/") or hdr.startswith("target/"):
                violations.append(
                    f"{rel_path}:{line_no}: [lex] disallowed include path '\"{hdr}\"' outside HAL"
                )
                continue
            inc_candidate = (root / "include" / hdr).resolve()
            local_candidate = (abs_path.parent / hdr).resolve()
            inc_root = (root / "include").resolve()
            src_root = (root / "src").resolve()

            resolved: Optional[Path] = None
            if local_candidate.is_file():
                resolved = local_candidate
            elif inc_candidate.is_file():
                resolved = inc_candidate

            if resolved is not None:
                in_allowed = (
                    resolved.is_relative_to(inc_root) or resolved.is_relative_to(src_root)
                )
                if not in_allowed:
                    violations.append(
                        f"{rel_path}:{line_no}: [lex] include '\"{hdr}\"' escapes include/ and src/"
                    )
            continue

    # Forbidden low-level tokens & hardware attributes (comments & strings stripped)
    for line_no, line in enumerate(stripped.splitlines(), start=1):
        if FORBIDDEN_HW_ATTR_RE.search(line):
            violations.append(
                f"{rel_path}:{line_no}: [lex] hardware/linker __attribute__ (section/interrupt/naked/isr) is forbidden outside HAL"
            )
        for m in FORBIDDEN_TOKEN_RE.finditer(line):
            tok = m.group(1)
            violations.append(
                f"{rel_path}:{line_no}: [lex] forbidden low-level token '{tok}' outside HAL"
            )

    return violations


def _resolve_ast_file(raw_file: Optional[str], root: Path) -> Optional[str]:
    if not raw_file:
        return None
    p = Path(raw_file)
    if not p.is_absolute():
        p = (root / p).resolve()
    else:
        p = p.resolve()
    try:
        return p.relative_to(root.resolve()).as_posix()
    except ValueError:
        return None


def _is_checked_rel_file(rel: Optional[str]) -> bool:
    if not rel:
        return False
    if not (rel.startswith("src/") or rel.startswith("include/")):
        return False
    if classify_path(rel) == "hal":
        return False
    return True


def _collect_hal_declared_names(root: Path) -> Set[str]:
    """Collect any top-level names declared in include/hal*.h (including non-hal_ prefixed)."""
    names: Set[str] = set()
    clang_bin = find_tool("clang")
    hal_headers: List[Path] = []
    inc = root / "include"
    if (inc / "hal.h").is_file():
        hal_headers.append(inc / "hal.h")
    hal_headers.extend(sorted(inc.glob("hal_*.h")))

    for hdr in hal_headers:
        proc = subprocess.run(
            [
                clang_bin,
                "-std=c11",
                f"-I{inc}",
                "-Xclang",
                "-ast-dump=json",
                "-fsyntax-only",
                "-x",
                "c-header",
                str(hdr),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if not proc.stdout.lstrip().startswith("{"):
            continue
        try:
            ast = json.loads(proc.stdout)
        except json.JSONDecodeError:
            continue
        cur_file: Optional[str] = None

        def walk_hal(node: Any) -> None:
            nonlocal cur_file
            if not isinstance(node, dict):
                return
            loc = node.get("loc", {})
            exp = loc.get("expansionLoc", loc) if isinstance(loc, dict) else {}
            if isinstance(exp, dict) and "file" in exp:
                cur_file = _resolve_ast_file(exp["file"], root)
            if not node.get("isImplicit") and cur_file and classify_path(cur_file) == "hal":
                kind = node.get("kind")
                name = node.get("name")
                if name and kind in ("FunctionDecl", "VarDecl", "EnumConstantDecl"):
                    names.add(name)
            for child in node.get("inner", []) or []:
                walk_hal(child)

        walk_hal(ast)
    return names


def check_clang_ast(
    root: Path,
    rel_path: str,
    mode: str,
    hal_declared_names: Set[str],
) -> List[str]:
    violations: List[str] = []
    seen: Set[str] = set()
    root = root.resolve()
    abs_path = root / rel_path
    tu_layer = classify_path(rel_path)

    clang_bin = find_tool("clang")
    cmd = [
        clang_bin,
        "-std=c11",
        *clang_sysroot_flags(),
        f"-I{root / 'include'}",
        "-Xclang",
        "-ast-dump=json",
        "-fsyntax-only",
    ]
    if rel_path.endswith(".h"):
        cmd.extend(["-x", "c-header"])
    cmd.append(str(abs_path))

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)

    if mode == "full" and proc.returncode != 0:
        err_lines = [l for l in proc.stderr.splitlines() if l.strip()]
        summary = " | ".join(err_lines[:4]) if err_lines else f"exit {proc.returncode}"
        return [f"{rel_path}:1: [ast] clang syntax/compile error: {summary}"]

    stdout_stripped = proc.stdout.lstrip()
    if not stdout_stripped.startswith("{"):
        err_lines = [l for l in proc.stderr.splitlines() if l.strip()]
        summary = " | ".join(err_lines[:4]) if err_lines else f"exit {proc.returncode}"
        return [f"{rel_path}:1: [ast] failed to produce AST JSON: {summary}"]

    try:
        ast = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return [f"{rel_path}:1: [ast] invalid AST JSON: {exc}"]

    def add_violation(file_rel: str, line: int, msg: str) -> None:
        key = f"{file_rel}:{line}:{msg}"
        if key not in seen:
            seen.add(key)
            violations.append(f"{file_rel}:{line}: [ast] {msg}")

    cur_file: Optional[str] = None
    cur_line: int = 1

    def update_loc_obj(loc_obj: Any) -> Tuple[Optional[str], int, Optional[str]]:
        """Update stateful file/line from a Clang loc object.

        Returns (expansion_rel_file, expansion_line, spelling_rel_file).
        """
        nonlocal cur_file, cur_line
        spelling_rel: Optional[str] = None
        if not isinstance(loc_obj, dict) or not loc_obj:
            return cur_file, cur_line, None

        exp = loc_obj.get("expansionLoc")
        spl = loc_obj.get("spellingLoc")
        if isinstance(exp, dict):
            if "file" in exp:
                cur_file = _resolve_ast_file(exp["file"], root)
            if "line" in exp:
                cur_line = int(exp["line"])
        else:
            if "file" in loc_obj:
                cur_file = _resolve_ast_file(loc_obj["file"], root)
            if "line" in loc_obj:
                cur_line = int(loc_obj["line"])

        if isinstance(spl, dict) and "file" in spl:
            spelling_rel = _resolve_ast_file(spl["file"], root)
        return cur_file, cur_line, spelling_rel

    def check_node(node: Any) -> None:
        nonlocal cur_file, cur_line
        if not isinstance(node, dict):
            return

        loc_file, loc_line, spelling_rel = update_loc_obj(node.get("loc"))

        # Check range.begin for file/line updates only when loc itself had no info
        rng = node.get("range")
        if isinstance(rng, dict) and isinstance(rng.get("begin"), dict):
            if not node.get("loc"):
                b_file, b_line, b_spl = update_loc_obj(rng["begin"])
                loc_file, loc_line = b_file, b_line
                if b_spl and not spelling_rel:
                    spelling_rel = b_spl

        # Do not skip macro expansion nodes purely for spellingLoc, only skip implicit compiler nodes
        if node.get("isImplicit"):
            for child in node.get("inner", []) or []:
                check_node(child)
            return

        active_file = loc_file
        active_line = loc_line

        if _is_checked_rel_file(active_file) or _is_checked_rel_file(spelling_rel):
            report_file = active_file if _is_checked_rel_file(active_file) else spelling_rel
            assert report_file is not None
            kind = node.get("kind", "")
            cast_kind = node.get("castKind", "")

            if cast_kind == "IntegralToPointer":
                add_violation(
                    report_file,
                    active_line,
                    "IntegralToPointer cast (direct MMIO register access) is forbidden outside HAL",
                )
            elif cast_kind == "PointerToIntegral":
                add_violation(
                    report_file,
                    active_line,
                    "PointerToIntegral cast is forbidden outside HAL",
                )

            t_obj = node.get("type")
            if isinstance(t_obj, dict):
                qt = f"{t_obj.get('qualType', '')} {t_obj.get('desugaredQualType', '')}"
                if VOLATILE_QUAL_RE.search(qt):
                    add_violation(
                        report_file,
                        active_line,
                        "volatile-qualified type/access is forbidden outside HAL",
                    )

            if kind in ("GCCAsmStmt", "MSAsmStmt", "FileScopeAsmDecl"):
                add_violation(
                    report_file,
                    active_line,
                    f"inline assembly ({kind}) is forbidden outside HAL",
                )

            if kind == "RecordDecl" and node.get("tagUsed") == "union":
                for child in node.get("inner", []) or []:
                    if isinstance(child, dict) and child.get("kind") == "FieldDecl":
                        ft = child.get("type", {})
                        fqt = f"{ft.get('qualType', '')} {ft.get('desugaredQualType', '')}"
                        if "*" in fqt:
                            add_violation(
                                report_file,
                                active_line,
                                f"union containing pointer field '{child.get('name', '?')}' (pointer punning) is forbidden outside HAL",
                            )

            # Local extern variable / non-static function prototype checks in .c files
            if report_file.startswith("src/") and report_file.endswith(".c"):
                if kind == "VarDecl" and node.get("storageClass") == "extern":
                    add_violation(
                        report_file,
                        active_line,
                        f"local extern variable '{node.get('name', '?')}' is forbidden in .c; declare shared interfaces in include/*.h",
                    )
                if kind == "FunctionDecl" and node.get("storageClass") != "static":
                    has_body = any(
                        isinstance(c, dict) and c.get("kind") == "CompoundStmt"
                        for c in (node.get("inner") or [])
                    )
                    if not has_body:
                        add_violation(
                            report_file,
                            active_line,
                            f"local external function prototype '{node.get('name', '?')}' is forbidden in .c; include header from include/",
                        )

            # Layer 3 (app) exclusive restriction: no low-level HAL bus/GPIO/init references
            if kind == "DeclRefExpr":
                in_app_context = (tu_layer == "app") or (
                    active_file is not None and classify_path(active_file) == "app"
                )
                if in_app_context:
                    ref_decl = node.get("referencedDecl") or {}
                    ref_name = ref_decl.get("name", "")
                    if ref_name and (
                        ref_name.startswith("hal_")
                        or ref_name.startswith("HAL_")
                        or ref_name in hal_declared_names
                    ):
                        if ref_name not in APP_ALLOWED_HAL:
                            add_violation(
                                report_file,
                                active_line,
                                f"app layer cannot reference low-level HAL symbol '{ref_name}' (allowed: {', '.join(sorted(APP_ALLOWED_HAL))})",
                            )

        for child in node.get("inner", []) or []:
            check_node(child)

    check_node(ast)
    return violations


def check_nm_symbols(root: Path, rel_path: str, hal_declared_names: Set[str]) -> List[str]:
    if classify_path(rel_path) != "app" or not rel_path.endswith(".c"):
        return []
    clang_bin = find_tool("clang")
    nm_bin = find_tool("nm")
    root = root.resolve()
    violations: List[str] = []

    with tempfile.TemporaryDirectory() as td:
        obj = Path(td) / "unit.o"
        c_proc = subprocess.run(
            [
                clang_bin,
                "-std=c11",
                *clang_sysroot_flags(),
                f"-I{root / 'include'}",
                "-c",
                str(root / rel_path),
                "-o",
                str(obj),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if c_proc.returncode != 0:
            err = " | ".join(l for l in c_proc.stderr.splitlines() if l.strip())[:300]
            return [f"{rel_path}:1: [nm] compile failed: {err}"]

        nm_proc = subprocess.run(
            [nm_bin, "-u", str(obj)],
            capture_output=True,
            text=True,
            check=False,
        )
        if nm_proc.returncode != 0:
            return [f"{rel_path}:1: [nm] nm failed: {nm_proc.stderr.strip()}"]

        for raw in nm_proc.stdout.splitlines():
            sym = raw.strip()
            if not sym:
                continue
            # Strip leading underscore on macOS Mach-O symbols
            norm = sym[1:] if sym.startswith("_") else sym
            if (norm.startswith("hal_") or norm in hal_declared_names) and norm not in APP_ALLOWED_HAL:
                violations.append(
                    f"{rel_path}:1: [nm] app object references forbidden HAL symbol '{norm}'"
                )
    return violations


def _discover_checked_files(root: Path) -> List[str]:
    files: List[str] = []
    for base in ("include", "src"):
        d = root / base
        if not d.is_dir():
            continue
        for p in sorted(d.rglob("*")):
            if not p.is_file() or p.suffix not in (".c", ".h"):
                continue
            rel = p.relative_to(root).as_posix()
            if classify_path(rel) != "hal":
                files.append(rel)
    return sorted(files)


def check_repository(
    root: Path,
    mode: str = "full",
    target_rel_path: Optional[str] = None,
) -> List[str]:
    root = root.resolve()
    violations: List[str] = []
    hal_declared_names = _collect_hal_declared_names(root)

    if target_rel_path is not None:
        rel = target_rel_path.replace("\\", "/").lstrip("./")
        if classify_path(rel) == "hal":
            return []
        targets = [rel]
    else:
        targets = _discover_checked_files(root)

    for rel in targets:
        if not (root / rel).is_file():
            continue
        violations.extend(check_lexical_and_preprocessor(root, rel))
        violations.extend(check_clang_ast(root, rel, mode, hal_declared_names))
        if mode == "full":
            violations.extend(check_nm_symbols(root, rel, hal_declared_names))

    # Deduplicate while preserving order
    deduped: List[str] = []
    seen: Set[str] = set()
    for v in violations:
        if v not in seen:
            seen.add(v)
            deduped.append(v)
    return deduped


def main() -> int:
    parser = argparse.ArgumentParser(description="3-layer embedded static analysis guardrail")
    parser.add_argument("--mode", choices=("full", "pre-tool"), default="full")
    parser.add_argument("--root", default=str(REPO_ROOT))
    parser.add_argument("--file", default=None, dest="target_file")
    args = parser.parse_args()

    violations = check_repository(
        Path(args.root),
        mode=args.mode,
        target_rel_path=args.target_file,
    )
    if violations:
        print("[Guardrail] FAILED — 3-layer static analysis violations detected:", file=sys.stderr)
        for v in violations:
            print(f"  - {v}", file=sys.stderr)
        return 1

    label = args.target_file if args.target_file else "all src/ & include/ files"
    print(f"[Guardrail] OK: {label} passed 3-layer static analysis ({args.mode}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
