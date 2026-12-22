#!/usr/bin/env python3
"""Antigravity PreToolUse hook enforcing HAL protection and 3-layer isolation.

Scope (intentionally narrow):
  1. File edits to HAL (include/hal.h, include/hal_*.h, target/**) -> deny
  2. File edits to src/** / include/** -> in-memory 3-layer static analysis, deny on violation
  3. Shell commands -> deny only when a *write target* is a protected path
     (HAL or the minimal guardrail core), or when they bypass the pre-commit hook.
     Read-only access (cat, grep, cp FROM target/, running scripts, ...) is allowed.

Protected guardrail core (AI must not modify):
  .agents/hooks.json, scripts/pre_tool_hook.py, .pre-commit-config.yaml, .git/hooks/**

IMPORTANT: stdout must strictly conform to protojson PreToolUseHookResult:
  {"decision": "allow"} / {"decision": "deny", "reason": "..."}
Exit code is always 0.
"""

from __future__ import annotations

import fnmatch
import glob
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent.resolve()
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import guardrail_check  # noqa: E402

GUARDRAIL_CORE_FILES = (
    ".agents/hooks.json",
    "scripts/pre_tool_hook.py",
    ".pre-commit-config.yaml",
)

HAL_DENY_MSG = (
    "🔒 HALレイヤ (include/hal*.h, target/**) はAIから変更できません。"
    "既存の include/hal.h API を使用するか、人間に変更を依頼してください。"
)
GUARDRAIL_DENY_MSG = (
    "🛡️ ガードレール中核ファイル (.agents/hooks.json, scripts/pre_tool_hook.py, "
    ".pre-commit-config.yaml, .git/hooks) はAIから変更できません。"
)
BYPASS_DENY_MSG = (
    "🛡️ pre-commit フックをバイパスする操作 (--no-verify / SKIP= / hooksPath / pre-commit uninstall) は禁止されています。"
)

# --- Hook-bypass detection -------------------------------------------------
NO_VERIFY_RE = re.compile(
    r"\bgit\b[^;&|\n]*\bcommit\b[^;&|\n]*(?:--no-verify|\s-[a-zA-Z]*n(?:\s|$))"
)
SKIP_ENV_RE = re.compile(r"\bSKIP=\S*[^;&|\n]*\bgit\b[^;&|\n]*\bcommit\b")
HOOKS_PATH_RE = re.compile(r"\bgit\b[^;&|\n]*\bconfig\b[^;&|\n]*\bhooksPath\b")
PRECOMMIT_UNINSTALL_RE = re.compile(r"\bpre-commit\s+uninstall\b")

# Fallback (unparseable commands / inline interpreters)
PROTECTED_TEXT_RE = re.compile(
    r"(?:\binclude/hal(?:\.h|_[A-Za-z0-9_]*\.h)|(?:^|[\s'\"=/])target/|"
    r"\.agents/hooks\.json|pre_tool_hook\.py|\.pre-commit-config\.yaml|\.git/hooks)"
)
FALLBACK_MUTATION_RE = re.compile(
    r"(?:>|\b(?:rm|mv|cp|tee|truncate|dd|chmod|patch)\b|\bsed\s+-[a-zA-Z]*i)"
)
INLINE_INTERPRETERS = {"python", "python3", "perl", "ruby", "node", "sh", "bash", "zsh"}
WRAPPER_CMDS = {"sudo", "env", "command", "nohup", "time", "exec", "nice"}
DELETE_OR_WRITE_ALL_ARGS = {
    "rm", "rmdir", "unlink", "truncate", "chmod", "chown", "chgrp", "touch", "tee", "shred", "mv",
}
COPY_LIKE_LAST_ARG = {"cp", "install", "ln", "rsync"}
GIT_PATH_SUBCMDS = {"checkout", "restore", "rm", "mv"}

MUTATION_ARG_KEYS = (
    "Content", "CodeContent", "Target", "Replacement", "TargetContent",
    "ReplacementContent", "Edits", "ReplacementChunks", "Overwrite", "Append",
)


def emit(decision: str, reason: Optional[str] = None) -> None:
    payload: Dict[str, str] = {"decision": decision}
    if reason:
        payload["reason"] = reason
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.exit(0)


# --- Path classification ---------------------------------------------------
def is_hal_rel(rel: str) -> bool:
    return (
        rel == "include/hal.h"
        or (rel.startswith("include/hal_") and rel.endswith(".h"))
        or rel == "target"
        or rel.startswith("target/")
    )


def classify_rel(rel: str) -> Optional[str]:
    if is_hal_rel(rel):
        return "hal"
    if rel in GUARDRAIL_CORE_FILES or rel == ".git/hooks" or rel.startswith(".git/hooks/"):
        return "guardrail"
    return None


def protected_anchors() -> Dict[str, str]:
    anchors: Dict[str, str] = {"include/hal.h": "hal", "target": "hal", ".git/hooks": "guardrail"}
    inc = REPO_ROOT / "include"
    if inc.is_dir():
        for p in inc.glob("hal_*.h"):
            anchors[p.relative_to(REPO_ROOT).as_posix()] = "hal"
    for g in GUARDRAIL_CORE_FILES:
        anchors[g] = "guardrail"
    return anchors


def classify_abs(abs_path: str, allow_ancestor: bool = True) -> Optional[str]:
    """Return 'hal'/'guardrail' if writing to abs_path could modify a protected file."""
    norm = os.path.normpath(abs_path)
    root = str(REPO_ROOT)
    if norm == root or norm.startswith(root + os.sep):
        rel = os.path.relpath(norm, root).replace(os.sep, "/")
        rel = "" if rel == "." else rel
    else:
        # Ancestor of the whole repository (e.g. `rm -rf ..`)
        if allow_ancestor and (root + os.sep).startswith(norm.rstrip(os.sep) + os.sep):
            return "hal"
        return None

    cat = classify_rel(rel)
    if cat:
        return cat
    if allow_ancestor:
        prefix = f"{rel}/" if rel else ""
        for anchor, a_cat in protected_anchors().items():
            if anchor.startswith(prefix):
                return a_cat
    return None


def classify_token(token: str, cwd: str, allow_ancestor: bool = True) -> Optional[str]:
    if not token or "$" in token or "`" in token:
        return None
    path = os.path.expanduser(token)
    abs_path = path if os.path.isabs(path) else os.path.join(cwd, path)

    if any(ch in token for ch in "*?["):
        for match in glob.glob(abs_path):
            cat = classify_abs(match, allow_ancestor)
            if cat:
                return cat
        for anchor, a_cat in protected_anchors().items():
            if fnmatch.fnmatch(str(REPO_ROOT / anchor), os.path.normpath(abs_path)):
                return a_cat
        return None
    return classify_abs(abs_path, allow_ancestor)


# --- Shell command analysis ------------------------------------------------
def _is_separator(tok: str) -> bool:
    return bool(tok) and all(c in ";&|()" for c in tok)


def _is_redirect(tok: str) -> bool:
    return bool(tok) and all(c in "<>&|" for c in tok) and ("<" in tok or ">" in tok)


def tokenize_segments(cmd: str) -> List[List[str]]:
    segments: List[List[str]] = []
    for line in cmd.splitlines() or [cmd]:
        lex = shlex.shlex(line, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        lex.commenters = ""
        current: List[str] = []
        for tok in lex:
            if _is_separator(tok):
                if current:
                    segments.append(current)
                current = []
            else:
                current.append(tok)
        if current:
            segments.append(current)
    return segments


def analyze_segment(seg: List[str], cwd: str) -> Tuple[List[Tuple[str, bool]], str, bool]:
    """Return (write_targets[(token, allow_ancestor)], new_cwd, is_inline_exec)."""
    words: List[str] = []
    writes: List[Tuple[str, bool]] = []
    i = 0
    while i < len(seg):
        tok = seg[i]
        if _is_redirect(tok):
            if ">" in tok and i + 1 < len(seg):
                writes.append((seg[i + 1], True))
            i += 2
            continue
        words.append(tok)
        i += 1

    # Strip env assignments and wrapper commands
    while words and (
        re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]) or os.path.basename(words[0]) in WRAPPER_CMDS
    ):
        words.pop(0)
    if not words:
        return writes, cwd, False

    prog = os.path.basename(words[0])
    args = words[1:]
    nonopt: List[str] = []
    end_of_opts = False
    for a in args:
        if not end_of_opts and a == "--":
            end_of_opts = True
            continue
        if not end_of_opts and a.startswith("-") and a != "-":
            continue
        nonopt.append(a)

    if prog == "cd":
        if nonopt and "$" not in nonopt[0]:
            target = os.path.expanduser(nonopt[0])
            cwd = os.path.normpath(target if os.path.isabs(target) else os.path.join(cwd, target))
        return writes, cwd, False

    if prog in DELETE_OR_WRITE_ALL_ARGS:
        writes.extend((a, True) for a in nonopt)
    elif prog in COPY_LIKE_LAST_ARG:
        if len(nonopt) >= 2:
            writes.append((nonopt[-1], True))
    elif prog == "dd":
        writes.extend((a[3:], True) for a in args if a.startswith("of="))
    elif prog == "sed":
        if any(a == "--in-place" or a.startswith("--in-place=") or re.match(r"^-[a-zA-Z]*i", a) for a in args):
            writes.extend((a, True) for a in nonopt)
    elif prog == "perl":
        if any(re.match(r"^-[a-zA-Z]*i", a) for a in args):
            writes.extend((a, True) for a in nonopt)
    elif prog == "git":
        if nonopt and nonopt[0] in GIT_PATH_SUBCMDS:
            writes.extend((a, True) for a in nonopt[1:])
    elif prog == "find":
        if any(a in ("-delete", "-exec", "-execdir") for a in args):
            for a in args:
                if a.startswith("-") or a in ("!", "("):
                    break
                writes.append((a, False))

    is_inline = prog in INLINE_INTERPRETERS and any(a in ("-c", "-e") or re.match(r"^-[a-zA-Z]*[ce]$", a) for a in args)
    return writes, cwd, is_inline


def handle_command(cmd: str, cwd: str) -> None:
    if not cmd.strip():
        emit("allow")

    if (
        NO_VERIFY_RE.search(cmd)
        or SKIP_ENV_RE.search(cmd)
        or HOOKS_PATH_RE.search(cmd)
        or PRECOMMIT_UNINSTALL_RE.search(cmd)
    ):
        emit("deny", BYPASS_DENY_MSG)

    try:
        segments = tokenize_segments(cmd)
    except ValueError:
        if PROTECTED_TEXT_RE.search(cmd) and FALLBACK_MUTATION_RE.search(cmd):
            emit("deny", HAL_DENY_MSG)
        emit("allow")
        return

    cur_cwd = cwd
    for seg in segments:
        writes, cur_cwd, is_inline = analyze_segment(seg, cur_cwd)
        for token, allow_ancestor in writes:
            cat = classify_token(token, cur_cwd, allow_ancestor)
            if cat == "hal":
                emit("deny", HAL_DENY_MSG)
            if cat == "guardrail":
                emit("deny", GUARDRAIL_DENY_MSG)
        if is_inline and PROTECTED_TEXT_RE.search(" ".join(seg)):
            emit("deny", HAL_DENY_MSG)

    emit("allow")


# --- File edit analysis ----------------------------------------------------
def reconstruct_content(target_path: Path, args: Dict[str, Any]) -> Optional[str]:
    for key in ("Content", "CodeContent"):
        if key in args and isinstance(args[key], str):
            content = args[key]
            if args.get("Append") and target_path.is_file():
                return target_path.read_text(encoding="utf-8", errors="replace") + content
            return content

    if not target_path.is_file():
        return None
    orig = target_path.read_text(encoding="utf-8", errors="replace")

    edits: List[Tuple[str, str]] = []
    if isinstance(args.get("Edits"), list):
        for item in args["Edits"]:
            if isinstance(item, dict) and "Target" in item and "Replacement" in item:
                edits.append((str(item["Target"]), str(item["Replacement"])))
    elif isinstance(args.get("ReplacementChunks"), list):
        for item in args["ReplacementChunks"]:
            if isinstance(item, dict) and "TargetContent" in item and "ReplacementContent" in item:
                edits.append((str(item["TargetContent"]), str(item["ReplacementContent"])))
    elif "Target" in args and "Replacement" in args:
        edits.append((str(args["Target"]), str(args["Replacement"])))
    elif "TargetContent" in args and "ReplacementContent" in args:
        edits.append((str(args["TargetContent"]), str(args["ReplacementContent"])))

    if not edits:
        return None

    spans: List[Tuple[int, int, str]] = []
    for tgt, rep in edits:
        if not tgt:
            return None
        start = orig.find(tgt)
        if start == -1:
            return None
        while start != -1:
            spans.append((start, start + len(tgt), rep))
            start = orig.find(tgt, start + len(tgt))

    spans.sort(key=lambda x: x[0])
    for i in range(1, len(spans)):
        if spans[i][0] < spans[i - 1][1]:
            return None

    parts: List[str] = []
    cursor = 0
    for s, e, rep in spans:
        parts.append(orig[cursor:s])
        parts.append(rep)
        cursor = e
    parts.append(orig[cursor:])
    return "".join(parts)


def run_preflight_static_analysis(rel: str, new_text: str) -> List[str]:
    with tempfile.TemporaryDirectory() as td:
        tmp_root = Path(td)
        for sub in ("include", "src"):
            src_dir = REPO_ROOT / sub
            if src_dir.is_dir():
                shutil.copytree(src_dir, tmp_root / sub)

        dest = tmp_root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(new_text, encoding="utf-8")

        violations = guardrail_check.check_repository(tmp_root, mode="pre-tool", target_rel_path=rel)

        # Header edits: re-check every src/**/*.c to catch macro/inline Trojan horses
        if rel.endswith(".h"):
            src_root = tmp_root / "src"
            if src_root.is_dir():
                for c_file in sorted(src_root.rglob("*.c")):
                    c_rel = c_file.relative_to(tmp_root).as_posix()
                    violations.extend(
                        guardrail_check.check_repository(tmp_root, mode="pre-tool", target_rel_path=c_rel)
                    )

        out: List[str] = []
        seen = set()
        for v in violations:
            if v not in seen:
                seen.add(v)
                out.append(v)
        return out


def handle_file_mutation(raw_path: str, args: Dict[str, Any]) -> None:
    p = Path(raw_path)
    target_path = Path(os.path.normpath(str(p if p.is_absolute() else (REPO_ROOT / p))))

    try:
        rel = target_path.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        emit("allow")
        return

    cat = classify_rel(rel)
    if cat == "hal":
        emit("deny", f"🔒 HALレイヤ ({rel}) はAIから変更できません。既存の include/hal.h API を使用するか、人間に変更を依頼してください。")
    if cat == "guardrail":
        emit("deny", f"🛡️ ガードレール中核ファイル ({rel}) はAIから変更できません。")

    if (rel.startswith("src/") or rel.startswith("include/")) and rel.endswith((".c", ".h")):
        new_text = reconstruct_content(target_path, args)
        if new_text is not None:
            violations = run_preflight_static_analysis(rel, new_text)
            if violations:
                emit("deny", "🚫 [静的解析ガードレール違反]\n" + "\n".join(violations[:5]))

    emit("allow")


def main() -> None:
    try:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
    except Exception:
        emit("allow")
        return

    tool_call = data.get("toolCall", {}) if isinstance(data, dict) else {}
    tool_name = str(tool_call.get("name", ""))
    raw_args = tool_call.get("args", {})
    if isinstance(raw_args, str):
        try:
            args = json.loads(raw_args)
        except json.JSONDecodeError:
            args = {}
    elif isinstance(raw_args, dict):
        args = raw_args
    else:
        args = {}

    if "CommandLine" in args or "command" in tool_name.lower():
        cwd = str(args.get("Cwd") or data.get("cwd") or REPO_ROOT)
        handle_command(str(args.get("CommandLine", "")), cwd)
        return

    raw_path = args.get("Path") or args.get("TargetFile") or args.get("file_path")
    if raw_path and any(k in args for k in MUTATION_ARG_KEYS):
        handle_file_mutation(str(raw_path), args)
        return

    emit("allow")


if __name__ == "__main__":
    main()
