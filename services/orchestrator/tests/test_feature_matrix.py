"""The 135-feature verification harness.

This is the automated test script for the blueprint. What it can and cannot do is worth being
precise about, because the repo already contains one tool that people mistake for this one:

- `scan_features.py` greps `# Feature N:` comments. It proves a COMMENT exists. CLAUDE.md is
  explicit that this is not the same as a feature working, and `features.json` carries that
  warning in its own payload.
- `tests/test_blueprint_features.py` asserts BEHAVIOUR for the ~45 features that have behavioural
  tests. That is the real evidence, and it is the strongest thing in this repo.
- This file is the third thing, and the one that was missing: it verifies the CLAIMS THEMSELVES.

It cannot execute 135 features — 20 of them are physical devices, and a test asserting that an
absent mmWave radar works would be a lie with a green tick next to it. What it can do, and does,
is make the matrix impossible to quietly overstate:

1. Every one of the 135 blueprint items has an entry. No silent omissions.
2. Every file cited as evidence exists. A refactor that moves or deletes an implementation fails
   here instead of leaving the matrix asserting a path that is gone.
3. Every test cited as proof exists and is collectible. A FULL/`verification: test` claim whose
   test was deleted fails here.
4. Nothing claims `verification: test` without naming a test, and nothing claims FULL on the
   strength of `verification: none`.
5. The hardware tier cannot claim FULL without naming hardware that is actually present.
6. The counts in the report match the matrix, so the summary and the detail cannot drift apart.

Run just this file:      pytest tests/test_feature_matrix.py -v
Print the whole matrix:  pytest tests/test_feature_matrix.py -s -k report
"""

import io
import json
import os
import re
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.dirname(HERE)
REPO = os.path.dirname(os.path.dirname(ENGINE))

MATRIX_PATH = os.path.join(REPO, "docs", "feature_matrix.json")
BLUEPRINT_PATH = os.path.join(REPO, "docs", "master_feature_blueprint.md")

TOTAL_FEATURES = 135
LAST_HARDWARE_FEATURE = 20

VALID_STATUS = {"FULL", "PARTIAL", "MISSING"}
VALID_VERIFICATION = {"test", "runtime", "source", "none"}
VALID_TIERS = {"hardware", "cpp", "rust", "julia", "python", "typescript"}

# The only hardware the system can actually assume is present: the Android phone, which is the
# camera, the IMU and — since AUDIO-04 — the audio output. Everything else in Part 1 is a device
# nobody has. A hardware item may only be FULL if it is satisfied by one of these.
PRESENT_HARDWARE = {4}


# =============================================================================================
# Fixtures
# =============================================================================================

@pytest.fixture(scope="module")
def matrix():
    with io.open(MATRIX_PATH, encoding="utf-8") as handle:
        return json.load(handle)["features"]


@pytest.fixture(scope="module")
def blueprint():
    """The 135 items from Parts 1 and 2 of master_feature_blueprint.md.

    Split on 'PART 3' first. Parts 3 and 4 contain their own numbered lists — the seven polyglot
    tiers, numbered 1-7 — and a parser that reads the whole file silently overwrites blueprint
    items 1-7 with language names. Confirmed by writing the naive version first and getting
    'Feature 1: Visual Studio 2022' out of it.
    """
    with io.open(BLUEPRINT_PATH, encoding="utf-8") as handle:
        text = handle.read()
    parts_1_and_2 = text.split("PART 3")[0]
    items = {}
    for line in parts_1_and_2.splitlines():
        match = re.match(r"^(\d+)\.\s+\*\*(.+?):?\*\*", line.strip())
        if match:
            items[int(match.group(1))] = match.group(2)
    return items


# =============================================================================================
# 1. Completeness — the matrix covers the blueprint exactly
# =============================================================================================

class TestCoverage:
    def test_blueprint_yields_exactly_135_items(self, blueprint):
        """If this fails, the blueprint was edited and every count below is measuring the wrong
        denominator."""
        assert len(blueprint) == TOTAL_FEATURES
        assert set(blueprint) == set(range(1, TOTAL_FEATURES + 1))

    def test_every_blueprint_feature_has_a_matrix_entry(self, matrix, blueprint):
        entries = {int(k) for k in matrix if not k.startswith("_")}
        missing = sorted(set(blueprint) - entries)
        assert not missing, f"blueprint features with no matrix entry: {missing}"

    def test_the_matrix_invents_no_features(self, matrix, blueprint):
        entries = {int(k) for k in matrix if not k.startswith("_")}
        extra = sorted(entries - set(blueprint))
        assert not extra, f"matrix entries with no blueprint feature: {extra}"


# =============================================================================================
# 2. Well-formedness — every claim is expressed in the vocabulary the report renders
# =============================================================================================

class TestSchema:
    def test_every_status_is_a_recognised_value(self, matrix):
        bad = {k: v.get("status") for k, v in _entries(matrix)
               if v.get("status") not in VALID_STATUS}
        assert not bad, f"unrecognised status values: {bad}"

    def test_every_verification_level_is_recognised(self, matrix):
        bad = {k: v.get("verification") for k, v in _entries(matrix)
               if v.get("verification") not in VALID_VERIFICATION}
        assert not bad, f"unrecognised verification values: {bad}"

    def test_every_tier_is_recognised(self, matrix):
        bad = {k: v.get("tier") for k, v in _entries(matrix) if v.get("tier") not in VALID_TIERS}
        assert not bad, f"unrecognised tier values: {bad}"

    def test_every_entry_explains_itself(self, matrix):
        """A status with no note is an assertion with no argument behind it."""
        bare = [k for k, v in _entries(matrix) if len(v.get("note", "")) < 30]
        assert not bare, f"entries whose note is too short to justify the status: {bare}"

    def test_hardware_features_are_tagged_as_hardware(self, matrix):
        wrong = [k for k, v in _entries(matrix)
                 if int(k) <= LAST_HARDWARE_FEATURE and v["tier"] != "hardware"]
        assert not wrong, f"Part 1 items not tagged hardware: {wrong}"

    def test_software_features_are_not_tagged_as_hardware(self, matrix):
        wrong = [k for k, v in _entries(matrix)
                 if int(k) > LAST_HARDWARE_FEATURE and v["tier"] == "hardware"]
        assert not wrong, f"Part 2 items tagged hardware: {wrong}"


# =============================================================================================
# 3. Evidence — the claims point at things that exist
# =============================================================================================

class TestEvidence:
    def test_every_cited_source_file_exists(self, matrix):
        """The guard against a matrix that keeps asserting a path a refactor moved."""
        missing = []
        for fid, entry in _entries(matrix):
            for path in entry.get("evidence", []):
                if not os.path.exists(os.path.join(REPO, path)):
                    missing.append(f"{fid} -> {path}")
        assert not missing, f"cited evidence files that do not exist: {missing}"

    def test_every_cited_test_file_exists(self, matrix):
        missing = []
        for fid, entry in _entries(matrix):
            for ref in entry.get("tests", []):
                path = os.path.join(ENGINE, ref.split("::")[0])
                if not os.path.exists(path):
                    missing.append(f"{fid} -> {ref}")
        assert not missing, f"cited test files that do not exist: {missing}"

    def test_every_cited_test_node_is_collectible(self, matrix):
        """A named class or function must actually be there — not just the file it lived in.

        Collected in one subprocess rather than one per node: pytest collection costs a second or
        two and there are dozens of references.
        """
        refs = sorted({ref for _, e in _entries(matrix) for ref in e.get("tests", [])
                       if "::" in ref})
        if not refs:
            pytest.skip("no node-level test references to check")
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "--collect-only", "-q", *refs],
            cwd=ENGINE, capture_output=True, text=True,
            env={**os.environ, "IPC_SECRET": os.environ.get("IPC_SECRET", "matrixcheck"),
                 "DASHBOARD_API_KEY": os.environ.get("DASHBOARD_API_KEY", "matrixcheck")},
        )
        assert proc.returncode == 0, (
            f"cited test nodes did not collect:\n{proc.stdout[-3000:]}\n{proc.stderr[-2000:]}")

    def test_a_claim_of_test_verification_names_a_test(self, matrix):
        """`verification: test` with no `tests` key is the exact overstatement this file exists
        to catch."""
        unbacked = [k for k, v in _entries(matrix)
                    if v["verification"] == "test" and not v.get("tests")]
        assert not unbacked, f"claim 'verified by test' with no test named: {unbacked}"

    def test_a_claim_of_source_verification_names_the_source(self, matrix):
        unbacked = [k for k, v in _entries(matrix)
                    if v["verification"] == "source" and not v.get("evidence")]
        assert not unbacked, f"claim 'verified by source' with no source named: {unbacked}"


# =============================================================================================
# 4. Honesty — the combinations that would be a lie are impossible
# =============================================================================================

class TestHonesty:
    def test_nothing_is_fully_implemented_and_wholly_unverified(self, matrix):
        """FULL means 'reachable from the running system'. Nobody can claim that having neither
        run it nor read it."""
        bad = [k for k, v in _entries(matrix)
               if v["status"] == "FULL" and v["verification"] == "none"]
        assert not bad, f"FULL with verification 'none': {bad}"

    def test_a_missing_feature_claims_no_verification(self, matrix):
        """You cannot have tested something that is not implemented."""
        bad = [k for k, v in _entries(matrix)
               if v["status"] == "MISSING" and v["verification"] in ("test", "runtime")]
        assert not bad, f"MISSING but claiming test/runtime verification: {bad}"

    def test_a_missing_feature_cites_no_implementation(self, matrix):
        bad = [k for k, v in _entries(matrix) if v["status"] == "MISSING" and v.get("evidence")]
        assert not bad, f"MISSING but citing implementation files: {bad}"

    def test_hardware_is_only_full_where_the_device_is_actually_present(self, matrix):
        """The rule that keeps Part 1 honest. A driver for a device nobody owns is PARTIAL at
        best — the blueprint item is the DEVICE, and writing its bridge does not conjure it."""
        bad = [k for k, v in _entries(matrix)
               if v["tier"] == "hardware" and v["status"] == "FULL"
               and int(k) not in PRESENT_HARDWARE]
        assert not bad, (
            f"hardware claimed FULL without the device being present: {bad}. "
            f"Only {sorted(PRESENT_HARDWARE)} (the phone) is physically present.")

    def test_features_blocked_on_absent_hardware_are_not_full(self, matrix):
        """Cross-tier consistency: a software feature whose input is a device the matrix itself
        says is MISSING cannot be FULL. Beamforming (70) and wind cancellation (68) both need the
        stereo array (1); currency micro-textures (125) need the macro lens (9); thermal appliance
        state (131) needs the FLIR (10)."""
        blocked_by = {68: 1, 70: 1, 125: 9, 131: 10}
        for software, hardware in blocked_by.items():
            if matrix[str(hardware)]["status"] == "MISSING":
                assert matrix[str(software)]["status"] != "FULL", (
                    f"Feature {software} is FULL but its required hardware "
                    f"(Feature {hardware}) is MISSING")


# =============================================================================================
# 5. Cross-check against the comment index
# =============================================================================================

class TestAgainstCommentScan:
    """`scan_features.py`'s output is weak evidence, but it is not zero evidence: a feature the
    matrix says is implemented, with no comment anywhere in the tree, is worth a second look."""

    @pytest.fixture(scope="class")
    def scanned(self):
        path = os.path.join(REPO, "features.json")
        if not os.path.exists(path):
            pytest.skip("features.json not generated; run `python scan_features.py`")
        with io.open(path, encoding="utf-8") as handle:
            return {f["id"] for f in json.load(handle)["features"]}

    def test_implemented_features_are_traceable_in_the_source(self, matrix, scanned):
        untraceable = [k for k, v in _entries(matrix)
                       if v["status"] == "FULL" and int(k) not in scanned]
        assert not untraceable, (
            f"claimed FULL but no `Feature N:` comment anywhere in the tree: {untraceable}. "
            f"Either the implementation is not tagged, or the claim is wrong.")

    def test_features_the_scan_cannot_find_are_not_all_missing(self, matrix, scanned):
        """The inverse sanity check: the scan finds 125 of 135, and the 10 it does not find should
        be exactly the untagged ones. If a scan-invisible feature is claimed FULL, one of the two
        is wrong — caught above. This asserts the reverse never silently becomes true either."""
        unscanned = set(range(1, TOTAL_FEATURES + 1)) - scanned
        for fid in unscanned:
            assert matrix[str(fid)]["status"] in ("MISSING", "PARTIAL"), (
                f"Feature {fid} has no source comment yet is claimed "
                f"{matrix[str(fid)]['status']}")


# =============================================================================================
# 6. The report
# =============================================================================================

class TestReport:
    def test_report(self, matrix, blueprint, capsys):
        """Renders the full 135-row matrix. `pytest -s -k report` to read it."""
        rows = sorted(_entries(matrix), key=lambda kv: int(kv[0]))
        with capsys.disabled():
            print("\n\n" + "=" * 100)
            print(" 135-FEATURE VERIFICATION MATRIX")
            print("=" * 100)
            print(f"{'ID':>4}  {'STATUS':<8} {'VERIFIED':<8} {'TIER':<11} FEATURE")
            print("-" * 100)
            section = None
            for fid, entry in rows:
                new_section = "HARDWARE" if int(fid) <= LAST_HARDWARE_FEATURE else "SOFTWARE"
                if new_section != section:
                    section = new_section
                    print(f"\n--- PART {'1: ' + section if section == 'HARDWARE' else '2: ' + section} ---")
                print(f"{fid:>4}  {entry['status']:<8} {entry['verification']:<8} "
                      f"{entry['tier']:<11} {blueprint[int(fid)][:44]}")
            print("\n" + "=" * 100)
            for label, keys in (("PART 1 (hardware, 1-20)", range(1, 21)),
                                ("PART 2 (software, 21-135)", range(21, 136)),
                                ("ALL 135", range(1, 136))):
                counts = _counts(matrix, keys)
                total = sum(counts.values())
                print(f"{label:<28} "
                      f"FULL {counts['FULL']:>3} ({counts['FULL'] / total:5.1%})   "
                      f"PARTIAL {counts['PARTIAL']:>3} ({counts['PARTIAL'] / total:5.1%})   "
                      f"MISSING {counts['MISSING']:>3} ({counts['MISSING'] / total:5.1%})")
            ver = {}
            for _, entry in rows:
                ver[entry["verification"]] = ver.get(entry["verification"], 0) + 1
            print(f"\nVerification strength: "
                  + "   ".join(f"{k} {ver.get(k, 0)}" for k in
                               ("test", "runtime", "source", "none")))
            print("=" * 100 + "\n")

    def test_counts_are_internally_consistent(self, matrix):
        """Guards the summary against drifting from the rows it summarises."""
        all_counts = _counts(matrix, range(1, TOTAL_FEATURES + 1))
        hw = _counts(matrix, range(1, LAST_HARDWARE_FEATURE + 1))
        sw = _counts(matrix, range(LAST_HARDWARE_FEATURE + 1, TOTAL_FEATURES + 1))
        assert sum(all_counts.values()) == TOTAL_FEATURES
        for status in VALID_STATUS:
            assert all_counts[status] == hw[status] + sw[status]


# =============================================================================================

def _entries(matrix):
    return [(k, v) for k, v in matrix.items() if not k.startswith("_")]


def _counts(matrix, ids):
    counts = {status: 0 for status in VALID_STATUS}
    for fid in ids:
        counts[matrix[str(fid)]["status"]] += 1
    return counts
