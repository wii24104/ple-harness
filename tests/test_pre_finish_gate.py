"""Offline unit tests for serve.py retry jitter and pre_finish_gate checks."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import pathlib
import shlex
import subprocess
import sys
import tempfile
import types
import unittest
import warnings
import zipfile

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
SERVE_PATH = REPO_ROOT / "serve.py"


def _load_serve_module() -> types.ModuleType:
  """Loads serve.py offline, stubbing optional runtime deps if absent."""
  created_stubs: list[str] = []
  if importlib.util.find_spec("openai") is None and "openai" not in sys.modules:
    openai_stub = types.ModuleType("openai")

    class _OpenAIError(Exception):
      pass

    class _APIError(_OpenAIError):
      pass

    class _APIStatusError(_APIError):
      status_code: int = 500

    class _AsyncOpenAI:
      def __init__(self, **kwargs):
        self.kwargs = kwargs

    openai_stub.OpenAIError = _OpenAIError
    openai_stub.APIError = _APIError
    openai_stub.APIStatusError = _APIStatusError
    openai_stub.AsyncOpenAI = _AsyncOpenAI
    sys.modules["openai"] = openai_stub
    created_stubs.append("openai")

  if "taskbridge" not in sys.modules:
    tb_stub = types.ModuleType("taskbridge")

    class _Session:
      pass

    class _MCPClient:
      pass

    class _TaskError(Exception):
      pass

    tb_stub.Session = _Session
    tb_stub.MCPClient = _MCPClient
    tb_stub.TaskError = _TaskError
    tb_stub.positive_int = lambda v, default=0: int(v) if v is not None else default
    tb_stub.time_share = lambda left, pct: left * pct / 100
    tb_stub.run = lambda *args, **kwargs: None
    sys.modules["taskbridge"] = tb_stub
    created_stubs.append("taskbridge")

  try:
    spec = importlib.util.spec_from_file_location("ple_serve_under_test", SERVE_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    with warnings.catch_warnings():
      warnings.simplefilter("error", SyntaxWarning)
      spec.loader.exec_module(mod)
    return mod
  finally:
    for name in created_stubs:
      sys.modules.pop(name, None)


serve = _load_serve_module()


def _run_artifact_script(cfg: dict) -> list[str]:
  cmd = (
      f"python3 -c {shlex.quote(serve._PRE_FINISH_CHECK_SCRIPT)} "
      f"{shlex.quote(json.dumps(cfg))}"
  )
  proc = subprocess.run(
      cmd, shell=True, check=False, capture_output=True, text=True, timeout=30
  )
  if proc.returncode != 0:
    raise AssertionError(
        f"Artifact script failed (rc={proc.returncode}):\n{proc.stderr}\n{proc.stdout}"
    )
  lines = proc.stdout.strip().splitlines()
  assert lines, f"Expected JSON output, got empty stdout (stderr={proc.stderr!r})"
  return json.loads(lines[-1])


class _FakeSession:
  def __init__(self, instruction: str = "", exec_handler=None):
    self.instruction = instruction
    self.workdir = "/"
    self.mcp_servers = []
    self.logs: list[str] = []
    self._exec_handler = exec_handler

  def time_left(self):
    return 600.0

  async def log(self, text: str) -> None:
    self.logs.append(text)

  async def exec(self, command: str, timeout_sec: int = 120) -> dict:
    if self._exec_handler is not None:
      return await self._exec_handler(command, timeout_sec)
    proc = subprocess.run(
        command, shell=True, check=False, capture_output=True, text=True, timeout=timeout_sec
    )
    return {
        "exit_code": proc.returncode,
        "output": proc.stdout + proc.stderr,
        "truncated": False,
        "timed_out": False,
    }


class TestSyntaxAndRetry(unittest.TestCase):
  def test_serve_and_embedded_script_compile_without_syntax_warnings(self):
    for label, src in (
        ("serve.py", SERVE_PATH.read_text(encoding="utf-8")),
        ("_PRE_FINISH_CHECK_SCRIPT", serve._PRE_FINISH_CHECK_SCRIPT),
    ):
      with warnings.catch_warnings():
        warnings.simplefilter("error", SyntaxWarning)
        compile(src, label, "exec")

  def test_retry_waits_has_at_least_seven_entries(self):
    self.assertGreaterEqual(len(serve.RETRY_WAITS), 7)
    self.assertTrue(all(w > 0 for w in serve.RETRY_WAITS))

  def test_retry_wait_with_jitter_bounds(self):
    for base in serve.RETRY_WAITS:
      for _ in range(25):
        val = serve.retry_wait_with_jitter(base)
        self.assertGreaterEqual(val, max(0.5, round(base * (1 - serve.RETRY_JITTER_RATIO), 1)))
        self.assertLessEqual(val, round(base * (1 + serve.RETRY_JITTER_RATIO), 1))
    self.assertEqual(serve.retry_wait_with_jitter(0), 0.0)
    self.assertEqual(serve.retry_wait_with_jitter(10, jitter_ratio=0.0), 10.0)


class TestSummaryChecks(unittest.TestCase):
  def test_placeholders_detected(self):
    for text in (
        "Shear value: TODO verify.",
        "Cost estimate: TBD",
        "Check formula (FIXME).",
        "Pending result ???",
        "placeholder text here",
    ):
      issues = serve._check_placeholder_issues(text)
      self.assertTrue(issues, f"Expected placeholder issue for: {text!r}")

  def test_clean_summary_has_no_placeholder_issues(self):
    text = (
        "Delivered /filesystem/output/report.pdf and /filesystem/output/calc.py. "
        "Verified governing shear demand = 450 plf (6.57 kN/m)."
    )
    self.assertEqual(serve._check_placeholder_issues(text), [])

  def test_system_prompt_forbids_stubs_and_requires_task_verification(self):
    self.assertIn("NEVER submit stub files", serve.SYSTEM)
    self.assertIn("verification, simulation, geometry, or clash-check scripts", serve.SYSTEM)
    self.assertIn("0 clashes/errors", serve.SYSTEM)
    self.assertIn("Python geometry self-check script", serve.SYSTEM)
    self.assertIn("clearances", serve.SYSTEM)

  def test_unit_consistency_clean_cases(self):
    cases = [
        "All SI: Shear = 45.2 kN, displacement = 18.2 mm, stress = 12.4 MPa.",
        "All Imperial: Shear = 450 plf, nail spacing = 6 in., span = 24 ft, load = 15.2 kip.",
        "Dual-unit parens: Shear = 450 plf (6.57 kN/m); Length = 20 ft (6.10 m).",
        "Dual-unit equals: Deflection = 12.7 mm = 0.50 in.",
        "Dual-unit arrow: Wind pressure = 100 psf -> 4.79 kPa.",
        "Table row:\n| Item | Demand |\n|---|---|\n| Shear | 450 plf | 6.57 kN/m |",
        "English preposition: Checked 12 in the model and 3 in Table 2; 2026 in Paris.",
        "Path ignored: Saved /filesystem/output/beam_24ft_300mm.xlsx (12 kN).",
        "NEC electrical: Conduit run = 120 ft using 75°C copper conductors (2 in. EMT).",
        "NEC dual temp: Conductor rated 75°C (167°F); conduit length = 120 ft.",
    ]
    for text in cases:
      with self.subTest(text=text):
        self.assertEqual(serve._check_unit_consistency(text), [])

  def test_unit_consistency_flags_unconverted_mixing(self):
    cases = [
        "Base shear: 120 kN. Allowable shear: 25 kip.",
        "Shear demand = 450 plf, resistance = 7.2 kN/m",
        "Span: 24 ft. Beam depth: 600 mm.",
        "Load = 120 kN. Span = 24 ft.",
        "Conductor rated 75°C; ambient 95°F; run = 120 ft.",
        "Rating 75°C; load = 15 kN; run = 120 ft.",
    ]
    for text in cases:
      with self.subTest(text=text):
        issues = serve._check_unit_consistency(text)
        self.assertTrue(issues, f"Expected unit mismatch issue for: {text!r}")

  def test_filesystem_mirror_instruction_detector(self):
    self.assertTrue(
        serve._instruction_requires_filesystem_mirror(
            "Write outputs to /filesystem/output/a.zip and /filesystem/filesystem/output/a.zip"
        )
    )
    self.assertFalse(
        serve._instruction_requires_filesystem_mirror(
            "Write outputs to /filesystem/output/a.zip"
        )
    )
    self.assertFalse(
        serve._instruction_requires_filesystem_mirror(
            "Write outputs to /filesystem/filesystem/output/a.zip"
        )
    )

  def test_extract_requested_outputs_patterns(self):
    self.assertEqual(
        serve._extract_requested_outputs(
            "Deliver /filesystem/proj_a/output/submission.zip and mention output/submission.zip "
            "plus submission.zip in your summary."
        ),
        ["/filesystem/proj_a/output/submission.zip"],
    )
    self.assertEqual(
        serve._extract_requested_outputs(
            "Write output/results.csv. Also generate /app/files/site/submission/model.ifc."
        ),
        ["/app/files/site/submission/model.ifc", "output/results.csv"],
    )
    self.assertEqual(
        serve._extract_requested_outputs("Package all deliverables into `submission.zip`."),
        ["submission.zip"],
    )

  def test_extract_requested_outputs_no_false_positives(self):
    prompts = [
        "Analyze the structural loads and summarize your findings.",
        "Read input/data.csv and save your report inside the output directory.",
        "Write charts to output/ or see https://example.com/output/demo.pdf for style.",
        "Avoid globs like output/*.csv, templates like output/filename.ext, or output/v1.0.",
    ]
    for prompt in prompts:
      with self.subTest(prompt=prompt):
        self.assertEqual(serve._extract_requested_outputs(prompt), [])


class TestArtifactScript(unittest.TestCase):
  def test_no_deliverables_flagged(self):
    with tempfile.TemporaryDirectory() as tmp:
      issues = _run_artifact_script({"roots": [tmp], "check_mirror": False})
      self.assertTrue(any("No deliverable files" in i for i in issues))

  def test_valid_artifacts_pass(self):
    with tempfile.TemporaryDirectory() as tmp:
      out = pathlib.Path(tmp) / "output"
      out.mkdir()
      (out / "calc.py").write_text("x = 1 + 2\nprint(x)\n", encoding="utf-8")
      (out / "model.ifc").write_text(
          "ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\n#1=IFCPROJECT('abc',$,'Demo');\nENDSEC;\n",
          encoding="utf-8",
      )
      (out / "summary.csv").write_text(
          "item,value,note\nbeam,12.5,information\ncolumn,3.4,nanometer\nstatus,N/A,finance\n",
          encoding="utf-8",
      )
      zpath = out / "bundle.zip"
      with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("results.csv", "member,ratio\nW1,0.82\nW2,0.91\n")
      issues = _run_artifact_script({"roots": [tmp], "check_mirror": False})
      self.assertEqual(issues, [])

  def test_zero_byte_bad_py_bad_ifc_flagged(self):
    with tempfile.TemporaryDirectory() as tmp:
      out = pathlib.Path(tmp) / "output"
      out.mkdir()
      (out / "empty.txt").write_bytes(b"")
      (out / "broken.py").write_text("def oops(\n", encoding="utf-8")
      (out / "bad.ifc").write_text("NOT AN IFC FILE\n", encoding="utf-8")
      issues = _run_artifact_script({"roots": [tmp], "check_mirror": False})
      joined = "\n".join(issues)
      self.assertIn("Empty 0-byte deliverable", joined)
      self.assertIn("SyntaxError in broken.py", joined)
      self.assertIn("Invalid IFC structure in bad.ifc", joined)

  def test_corrupt_zip_zero_byte_member_and_csv_errors_flagged(self):
    with tempfile.TemporaryDirectory() as tmp:
      out = pathlib.Path(tmp) / "output"
      out.mkdir()
      (out / "corrupt.zip").write_bytes(b"not a valid zip file")
      for err_token in ("NaN", "inf", "-inf", "#REF!", "#VALUE!", "#DIV/0!", "#NAME?", "#N/A"):
        zpath = out / f"bad_{abs(hash(err_token))}.zip"
        with zipfile.ZipFile(zpath, "w") as zf:
          zf.writestr("empty_member.txt", b"")
          zf.writestr("data.csv", f"col1,col2\nok,{err_token}\n")
        issues = _run_artifact_script({"roots": [tmp], "check_mirror": False})
        joined = "\n".join(issues)
        self.assertIn("Corrupt ZIP archive", joined)
        self.assertIn(f"Zero-byte file inside {zpath.name}: empty_member.txt", joined)
        self.assertIn(f"Spreadsheet/NaN error ({err_token}) in {zpath.name}:data.csv", joined)
        zpath.unlink()

  def test_mirror_checks(self):
    with tempfile.TemporaryDirectory() as tmp:
      fs_root = pathlib.Path(tmp)
      out1 = fs_root / "output"
      out1.mkdir(parents=True)
      (out1 / "deliverable.csv").write_text("a,b\n1,2\n", encoding="utf-8")

      # Duplicate dir missing entirely
      issues = _run_artifact_script(
          {"roots": [tmp], "check_mirror": True, "filesystem_root": tmp}
      )
      self.assertTrue(any("does not exist" in i for i in issues))

      # Duplicate dir exists but file missing
      out2 = fs_root / "filesystem" / "output"
      out2.mkdir(parents=True)
      issues = _run_artifact_script(
          {"roots": [tmp], "check_mirror": True, "filesystem_root": tmp}
      )
      self.assertTrue(any("Missing duplicated path mirror" in i for i in issues))

      # Content mismatch with same byte length
      (out2 / "deliverable.csv").write_text("a,b\n1,9\n", encoding="utf-8")
      issues = _run_artifact_script(
          {"roots": [tmp], "check_mirror": True, "filesystem_root": tmp}
      )
      self.assertTrue(any("Mirror content mismatch" in i for i in issues))

      # Size mismatch
      (out2 / "deliverable.csv").write_text("a,b\n1,200\n", encoding="utf-8")
      issues = _run_artifact_script(
          {"roots": [tmp], "check_mirror": True, "filesystem_root": tmp}
      )
      self.assertTrue(any("Mirror size mismatch" in i for i in issues))

      # Exact match passes
      (out2 / "deliverable.csv").write_text("a,b\n1,2\n", encoding="utf-8")
      issues = _run_artifact_script(
          {"roots": [tmp], "check_mirror": True, "filesystem_root": tmp}
      )
      self.assertEqual(issues, [])

  def test_python_stub_detection(self):
    with tempfile.TemporaryDirectory() as tmp:
      out = pathlib.Path(tmp) / "output"
      out.mkdir()
      (out / "pass_only.py").write_text('"""Stub module."""\nimport os\npass\n', encoding="utf-8")
      (out / "ellipsis_only.py").write_text("...\n", encoding="utf-8")
      (out / "func_stubs.py").write_text(
          "def solve(x):\n    raise NotImplementedError('todo')\n\ndef check():\n    pass\n",
          encoding="utf-8",
      )
      (out / "todo_comment.py").write_text(
          "def solve(x):\n    # TODO: wire full routing dataset\n    return x * 2\n",
          encoding="utf-8",
      )
      # Legitimate files that must NOT be flagged
      (out / "__init__.py").write_text('"""Package marker."""\n', encoding="utf-8")
      (out / "real_with_abstract.py").write_text(
          "class Base:\n    def run(self):\n        raise NotImplementedError\n\n"
          "class Impl(Base):\n    def run(self):\n        return {'placeholder': 'ok'}\n",
          encoding="utf-8",
      )
      issues = _run_artifact_script({"roots": [tmp], "check_mirror": False})
      joined = "\n".join(issues)
      self.assertIn("pass_only.py", joined)
      self.assertIn("ellipsis_only.py", joined)
      self.assertIn("func_stubs.py", joined)
      self.assertIn("todo_comment.py", joined)
      self.assertNotIn("__init__.py", joined)
      self.assertNotIn("real_with_abstract.py", joined)

  def test_requested_outputs_missing_wrong_folder_and_valid(self):
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as wd:
      fs_root = pathlib.Path(tmp)
      wrong = fs_root / "proj_a" / "submission.zip"
      wrong.parent.mkdir(parents=True)
      wrong.write_bytes(b"wrong-folder-zip")
      out_other = fs_root / "proj_a" / "output" / "other.csv"
      out_other.parent.mkdir(parents=True)
      out_other.write_text("a,b\n1,2\n", encoding="utf-8")

      # Missing requested absolute path -> blocks and lists existing files
      issues = _run_artifact_script({
          "roots": [tmp],
          "filesystem_root": tmp,
          "workdir": wd,
          "requested_outputs": ["/filesystem/proj_a/output/submission.zip"],
      })
      joined = "\n".join(issues)
      self.assertIn("missing /filesystem/proj_a/output/submission.zip", joined)
      self.assertIn("Existing files found:", joined)
      self.assertIn("proj_a/submission.zip", joined)
      self.assertIn("other.csv", joined)

      # 0-byte requested absolute path -> blocks as 0-byte
      target = fs_root / "proj_a" / "output" / "submission.zip"
      target.write_bytes(b"")
      issues = _run_artifact_script({
          "roots": [tmp],
          "filesystem_root": tmp,
          "workdir": wd,
          "requested_outputs": ["/filesystem/proj_a/output/submission.zip"],
      })
      self.assertTrue(any("0-byte /filesystem/proj_a/output/submission.zip" in i for i in issues))

      # Valid non-empty requested absolute path -> passes
      with zipfile.ZipFile(target, "w") as zf:
        zf.writestr("ok.csv", "k,v\n1,2\n")
      issues = _run_artifact_script({
          "roots": [tmp],
          "filesystem_root": tmp,
          "workdir": wd,
          "requested_outputs": ["/filesystem/proj_a/output/submission.zip"],
      })
      self.assertEqual(issues, [])

      # Missing relative path -> blocks with existing files
      issues = _run_artifact_script({
          "roots": [tmp],
          "filesystem_root": tmp,
          "workdir": wd,
          "requested_outputs": ["output/results.csv"],
      })
      self.assertTrue(any("missing output/results.csv" in i for i in issues))

      # Standalone submission.zip directly in workdir satisfies check with no generic error
      with tempfile.TemporaryDirectory() as empty_root, tempfile.TemporaryDirectory() as wd2:
        with zipfile.ZipFile(pathlib.Path(wd2) / "submission.zip", "w") as zf:
          zf.writestr("data.txt", "ok")
        issues = _run_artifact_script({
            "roots": [empty_root],
            "filesystem_root": empty_root,
            "workdir": wd2,
            "requested_outputs": ["submission.zip"],
        })
        self.assertEqual(issues, [])

      # Empty roots + missing standalone submission.zip reports (none)
      with tempfile.TemporaryDirectory() as empty_root, tempfile.TemporaryDirectory() as wd3:
        issues = _run_artifact_script({
            "roots": [empty_root],
            "filesystem_root": empty_root,
            "workdir": wd3,
            "requested_outputs": ["submission.zip"],
        })
        joined = "\n".join(issues)
        self.assertIn("missing submission.zip", joined)
        self.assertIn("(none)", joined)


class TestAgentPreFinishGate(unittest.TestCase):
  def test_pre_finish_gate_combines_summary_and_artifact_issues(self):
    seen_cmds: list[str] = []

    async def fake_exec(cmd: str, timeout_sec: int):
      seen_cmds.append(cmd)
      self.assertIn("python3 -c", cmd)
      self.assertNotIn("\x08", cmd)  # guard against literal backspace bug
      return {
          "exit_code": 0,
          "output": json.dumps(["Empty 0-byte deliverable: /filesystem/output/x.zip"]),
          "truncated": False,
          "timed_out": False,
      }

    session = _FakeSession(
        instruction="Save to /filesystem/output/x.zip and /filesystem/filesystem/output/x.zip",
        exec_handler=fake_exec,
    )
    agent = serve.Agent(session)
    issues = asyncio.run(
        agent.pre_finish_gate("Shear: 120 kN. Allowable: 25 kip. TODO verify.")
    )
    self.assertEqual(len(seen_cmds), 1)
    parsed_cfg = json.loads(shlex.split(seen_cmds[0])[-1])
    self.assertEqual(
        parsed_cfg["requested_outputs"],
        ["/filesystem/output/x.zip", "/filesystem/filesystem/output/x.zip"],
    )
    self.assertEqual(parsed_cfg["workdir"], "/")
    joined = "\n".join(issues)
    self.assertIn("placeholder", joined.lower())
    self.assertIn("SI & Imperial", joined)
    self.assertIn("Empty 0-byte deliverable", joined)


if __name__ == "__main__":
  unittest.main()
