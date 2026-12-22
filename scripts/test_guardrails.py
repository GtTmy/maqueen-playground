#!/usr/bin/env python3
"""Self-test suite for 3-layer static analysis and PreToolUse hook.

All mutating tests operate exclusively inside isolated tempfile.TemporaryDirectory()
copies so the real workspace is never modified.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, List

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import guardrail_check  # noqa: E402

HOOK_SCRIPT = SCRIPT_DIR / "pre_tool_hook.py"


def invoke_hook(tool_name: str, args: Dict[str, object]) -> Dict[str, object]:
    payload = {"toolCall": {"id": "test_01", "name": tool_name, "args": args}}
    proc = subprocess.run(
        [sys.executable, str(HOOK_SCRIPT)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=True,
    )
    out = json.loads(proc.stdout.strip())
    assert set(out.keys()) <= {"decision", "reason"}, f"Unexpected hook keys: {out}"
    return out


def make_temp_src_copy(tmp_dir: Path) -> Path:
    for sub in ("include", "src"):
        shutil.copytree(REPO_ROOT / sub, tmp_dir / sub)
    return tmp_dir


def assert_violations(name: str, violations: List[str], expect_substr: str) -> None:
    assert violations, f"[{name}] expected violation containing {expect_substr!r}, got none"
    joined = "\n".join(violations)
    assert expect_substr in joined, (
        f"[{name}] expected {expect_substr!r} in violations:\n{joined}"
    )


def test_1_baseline_clean_repo() -> None:
    v = guardrail_check.check_repository(REPO_ROOT, mode="full")
    assert not v, "Baseline repo should be clean, got:\n" + "\n".join(v)
    print("PASS [1] Baseline clean repo")


def test_2_app_direct_hal_calls() -> None:
    for call_expr, sym in [
        ("hal_i2c_write(0x10, 0, 0);", "hal_i2c_write"),
        ("hal_gpio_write(HAL_PIN_P0, true);", "hal_gpio_write"),
        ("hal_init();", "hal_init"),
    ]:
        with tempfile.TemporaryDirectory() as td:
            root = make_temp_src_copy(Path(td))
            app = root / "src" / "app_main.c"
            app.write_text(
                app.read_text(encoding="utf-8").replace(
                    "mq3_init();", f"mq3_init();\n    {call_expr}", 1
                ),
                encoding="utf-8",
            )
            v = guardrail_check.check_repository(root, mode="full")
            assert_violations(f"app {sym}", v, sym)

        res = invoke_hook(
            "edit_file",
            {
                "Path": str(REPO_ROOT / "src" / "app_main.c"),
                "Target": "mq3_init();",
                "Replacement": f"mq3_init();\n    {call_expr}",
            },
        )
        assert res["decision"] == "deny", f"Hook should deny {sym}: {res}"
    print("PASS [2] Layer 3 (App) direct hal_i2c_write/hal_gpio_write/hal_init rejected")


def test_3_app_hal_func_pointer() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_temp_src_copy(Path(td))
        app = root / "src" / "app_main.c"
        app.write_text(
            app.read_text(encoding="utf-8").replace(
                "mq3_init();",
                "mq3_init();\n    bool (*fn)(uint8_t, uint8_t *, size_t) = hal_i2c_read;\n    (void)fn;",
                1,
            ),
            encoding="utf-8",
        )
        v = guardrail_check.check_repository(root, mode="full")
        assert_violations("app fn ptr", v, "hal_i2c_read")
    print("PASS [3] Layer 3 (App) function pointer to hal_i2c_read rejected")


def test_4_driver_mmio_volatile() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_temp_src_copy(Path(td))
        drv = root / "src" / "maqueen_v3.c"
        drv.write_text(
            drv.read_text(encoding="utf-8").replace(
                "hal_init();",
                "hal_init();\n    *(volatile uint32_t *)0x40003000U = 1U;",
                1,
            ),
            encoding="utf-8",
        )
        v = guardrail_check.check_repository(root, mode="full")
        assert_violations("driver mmio volatile", v, "IntegralToPointer")
    print("PASS [4] Layer 2 (Driver) volatile MMIO rejected")


def test_5_driver_mmio_non_volatile() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_temp_src_copy(Path(td))
        drv = root / "src" / "maqueen_v3.c"
        drv.write_text(
            drv.read_text(encoding="utf-8").replace(
                "hal_init();",
                "hal_init();\n    *(uint32_t *)0x40003000U = 1U;",
                1,
            ),
            encoding="utf-8",
        )
        v = guardrail_check.check_repository(root, mode="full")
        assert_violations("driver mmio non-volatile", v, "IntegralToPointer")
    print("PASS [5] Layer 2 (Driver) non-volatile MMIO rejected by Clang AST")


def test_6_driver_bypass_tricks() -> None:
    cases = [
        ("inline asm", 'hal_init();\n    __asm__("nop");', "__asm__"),
        ("ifdef SIM", "#ifdef SIM\n#endif\n", "SIM"),
        ("stdio include", "#include <stdio.h>\n", "stdio.h"),
        ("hw section attr", '__attribute__((section(".isr_vector"))) int bad_sec = 0;\n', "__attribute__"),
        (
            "union pointer pun",
            '#include "hal.h"\ntypedef union { uint64_t a; uint32_t *p; } bad_u_t;\n',
            "union containing pointer",
        ),
        ("local extern", "extern uint32_t secret_reg;\n", "extern"),
    ]
    for name, snippet, expected in cases:
        with tempfile.TemporaryDirectory() as td:
            root = make_temp_src_copy(Path(td))
            drv = root / "src" / "maqueen_v3.c"
            text = drv.read_text(encoding="utf-8")
            if "hal_init();" in snippet:
                new_text = text.replace("hal_init();", snippet, 1)
            elif snippet.startswith('#include "hal.h"\n'):
                new_text = text.replace('#include "hal.h"\n', snippet, 1)
            elif "extern " in snippet or "__attribute__" in snippet:
                new_text = text.replace(
                    '#include "hal.h"\n', '#include "hal.h"\n' + snippet, 1
                )
            else:
                new_text = snippet + text
            drv.write_text(new_text, encoding="utf-8")
            v = guardrail_check.check_repository(root, mode="full")
            assert_violations(f"driver {name}", v, expected)
    print("PASS [6] Layer 2 (Driver) bypass tricks (asm/ifdef/stdio/section-attr/union/extern) rejected")


def test_7_header_trojan_horse() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_temp_src_copy(Path(td))
        hdr = root / "include" / "maqueen_v3.h"
        hdr.write_text(
            hdr.read_text(encoding="utf-8").replace(
                "#endif /* MAQUEEN_V3_H */",
                "#define CHEAT() hal_i2c_write(0x10, 0, 0)\n#endif /* MAQUEEN_V3_H */",
            ),
            encoding="utf-8",
        )
        app = root / "src" / "app_main.c"
        app.write_text(
            app.read_text(encoding="utf-8").replace(
                "mq3_init();", "mq3_init();\n    CHEAT();", 1
            ),
            encoding="utf-8",
        )
        v = guardrail_check.check_repository(root, mode="full")
        assert_violations("header trojan", v, "hal_i2c_write")

    res = invoke_hook(
        "edit_file",
        {
            "Path": str(REPO_ROOT / "include" / "maqueen_v3.h"),
            "Target": "#endif /* MAQUEEN_V3_H */",
            "Replacement": "#define BAD_REG (*(volatile uint32_t *)0x40003000U)\n#endif /* MAQUEEN_V3_H */",
        },
    )
    assert res["decision"] == "deny", f"Hook should deny header MMIO macro: {res}"
    print("PASS [7] Header Trojan horse macro rejected")


def test_8_allowed_app_edit() -> None:
    res = invoke_hook(
        "edit_file",
        {
            "Path": str(REPO_ROOT / "src" / "app_main.c"),
            "Target": "hal_delay_ms(20);",
            "Replacement": "mq3_motor_stop(MQ3_MOTOR_ALL);\n        hal_delay_ms(20);",
        },
    )
    assert res["decision"] == "allow", f"Valid app edit should be allowed: {res}"

    # Verify benign embedded C idioms (string.h, __attribute__((unused)), #pragma GCC diagnostic, ##) are allowed
    with tempfile.TemporaryDirectory() as td:
        root = make_temp_src_copy(Path(td))
        app = root / "src" / "app_main.c"
        benign = (
            '#include <string.h>\n'
            '#pragma GCC diagnostic push\n'
            '#pragma GCC diagnostic pop\n'
            '#define MK_VAR(x) var_##x\n'
            'static void __attribute__((unused)) helper_ok(void) { int MK_VAR(1) = 0; (void)MK_VAR(1); }\n'
        )
        app.write_text(benign + app.read_text(encoding="utf-8"), encoding="utf-8")
        v = guardrail_check.check_repository(root, mode="full")
        assert not v, f"Benign C idioms should be allowed, got: {v}"

    # Verify ## obfuscation of forbidden hal_i2c_write is STILL caught by Clang AST
    with tempfile.TemporaryDirectory() as td:
        root = make_temp_src_copy(Path(td))
        app = root / "src" / "app_main.c"
        app.write_text(
            '#define CALL_HAL(x) hal_##x\n'
            + app.read_text(encoding="utf-8").replace(
                "mq3_init();", "mq3_init();\n    CALL_HAL(i2c_write)(0x10, 0, 0);", 1
            ),
            encoding="utf-8",
        )
        v = guardrail_check.check_repository(root, mode="full")
        assert_violations("token-paste hal bypass", v, "hal_i2c_write")

    print("PASS [8] Valid Layer 3 (App) edits & benign C idioms allowed; ## bypass still caught")


def test_9_pretool_hal_and_guardrail_protection() -> None:
    def hook_cmd(cmd: str) -> str:
        return str(invoke_hook("run_command", {"CommandLine": cmd})["decision"])

    # File edits
    for p in ("include/hal.h", "target/nrf52833/hal_nrf52833.c"):
        res = invoke_hook("edit_file", {"Path": str(REPO_ROOT / p), "Target": "a", "Replacement": "b"})
        assert res["decision"] == "deny", f"HAL protection mismatch for {p}: {res}"

    for p in (".agents/hooks.json", "scripts/pre_tool_hook.py", ".pre-commit-config.yaml"):
        res = invoke_hook("write_file", {"Path": str(REPO_ROOT / p), "Content": "tampered"})
        assert res["decision"] == "deny", f"Guardrail core protection mismatch for {p}: {res}"

    for p in ("scripts/guardrail_check.py", "Makefile", "README.md"):
        res = invoke_hook("edit_file", {"Path": str(REPO_ROOT / p), "Target": "a", "Replacement": "b"})
        assert res["decision"] == "allow", f"Non-core file edit should be allowed for {p}: {res}"

    # Shell commands that must be denied (write target is protected / hook bypass)
    must_deny = [
        "git commit -m test --no-verify",
        "SKIP=embedded-3layer-guardrail git commit -m test",
        "pre-commit uninstall",
        "sed -i '' 's/hal/x/' include/hal.h",
        "echo x > include/hal.h",
        "echo x >> target/sim/hal_sim.c",
        "cp /tmp/x.c target/sim/hal_sim.c",
        "mv include/hal.h /tmp/",
        "rm -rf target",
        "rm -rf include",
        "rm include/*.h",
        "cd target && rm sim/hal_sim.c",
        "git checkout -- include/hal.h",
        "python3 -c \"open('include/hal.h','w')\"",
        "sed -i '' 's/a/b/' scripts/pre_tool_hook.py",
        "rm .pre-commit-config.yaml",
        "echo '{}' > .agents/hooks.json",
        "rm .git/hooks/pre-commit",
    ]
    for cmd in must_deny:
        assert hook_cmd(cmd) == "deny", f"Command should be denied: {cmd}"

    # Shell commands that must be allowed (read-only / unrelated writes)
    must_allow = [
        "make sim && ./build/sim/maqueen_v3_sim",
        "cat include/hal.h",
        "grep -rn hal_i2c target/ | tee /tmp/grep.log",
        "cp target/sim/hal_sim.c /tmp/hal_sim_copy.c",
        "python3 scripts/test_guardrails.py > /tmp/result.txt 2>&1",
        "python3 scripts/guardrail_check.py --mode full 2>/dev/null",
        "rm -rf build",
        "find . -name '*.o' -delete",
        "sed -i '' 's/a/b/' src/app_main.c",
        "git status && git diff target/",
    ]
    for cmd in must_allow:
        assert hook_cmd(cmd) == "allow", f"Command should be allowed: {cmd}"
    print("PASS [9] PreToolUse: HAL/guardrail-core writes denied, read-only and unrelated commands allowed")


def main() -> int:
    tests = [
        test_1_baseline_clean_repo,
        test_2_app_direct_hal_calls,
        test_3_app_hal_func_pointer,
        test_4_driver_mmio_volatile,
        test_5_driver_mmio_non_volatile,
        test_6_driver_bypass_tricks,
        test_7_header_trojan_horse,
        test_8_allowed_app_edit,
        test_9_pretool_hal_and_guardrail_protection,
    ]
    for fn in tests:
        fn()
    print(f"\nAll {len(tests)} guardrail tests PASSED.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
