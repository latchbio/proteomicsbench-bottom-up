# Reproduce and validate the public samples

The three samples are excluded from the scored benchmark. This guide covers
host grading, an isolated separate verifier, and the verified single-sample
Harbor oracle path. These checks do not establish six-hour model performance
or results on the private tasks.
No API keys, model calls, or GPUs are required.

## Install the verifier dependencies

From a complete checkout, use Python 3.13.14. Validation was tested with uv 0.13.6
on Linux; source preflight was also tested with uv 0.12.1 on macOS. The scripts themselves
require Python 3.11 or newer. The released verifier Dockerfile uses Python 3.13.

```sh
uv python install 3.13.14
uv venv --python 3.13.14 .venv
uv pip sync --python .venv/bin/python scripts/requirements.lock
.venv/bin/python scripts/sample_validation.py preflight
.venv/bin/python -m unittest discover -s tests -v
```

The lock includes the original vendored wheel and hashes for its dependencies.
It supports the tested host runtime; installing dependencies is an online setup
step. The validation loader forces LiteLLM's bundled local cost map before package
import to avoid its remote pricing-metadata fetch. The validation commands do not
call a model or dataset service. Dependency
versions can be deliberately refreshed using the input file:

```sh
uv pip compile --index-url https://pypi.org/simple --universal --python-version 3.13 \
  --generate-hashes scripts/requirements.in -o scripts/requirements.lock
```

`sample_manifest.json` records the original sample files' SHA-256 hashes and
upstream revision. Preflight fails if these files change, or if the answer path
does not match the declared artifact. A code-only sparse checkout can run grader
fixtures; use `preflight --require-data` to require all scientific inputs too.
Source verification is not a scientific reanalysis or a dependency-health check.

## Grade an answer without confusing reward and success

Write an answer to a JSON file, then use a new or empty output directory:

```sh
.venv/bin/python scripts/sample_validation.py grade eval-243826 answer.json \
  --output outputs/my-maize-check
```

The tool loads `tests/run_grader.py` and the installed original wheel without
modifying grader logic. It changes only the host output directory and copies
the answer into a temporary workspace under the filename required by the task.
Every actual numeric, label, composite, and hard-fail grader runs; no component
result is stubbed. `grader_result.json` and `eval_answer.json` are the original
verifier artifacts. The added `summary.json` exposes:

- `task_success`: the released aggregate `passed` flag. For the public samples,
  success requires every required check to pass. Use this for strict pass rate.
- `diagnostic_reward`: the released normalized score, which can be fractional
  even when `task_success` is false. Preserve it for diagnostics/training; do not
  call its mean the benchmark pass rate.
- `grading_status`: `graded` or `invalid_answer`. Missing files, malformed JSON,
  duplicate keys, non-finite values, and non-object JSON fail input preflight.
  Such an input has `task_success=false` and no diagnostic reward; this is the
  wrapper's validation policy, not a change to the original grader.

Exit 0 means **grading completed**, not that the answer passed. Exit 1 signals a
failed preflight/invalid answer; setup or execution errors exit 2. Never reuse a
nonempty output directory: this prevents stale artifacts from implying success.

For example, the maize answer with the expected site lists but `site_count=1876`
fails strict success while retaining reward `2/3`. Adding K126 to the AOS list
triggers the released veto and removes all reward. The accepted alternative with
`site_count=1788` and relocated K124 continues to pass. Tests also cover open
range endpoints, empty sets, missing fields, duplicate/order-invariant labels,
the worm normalization trap, and the contaminant accession gate.

`solution/solve.sh` writes reference answers directly. It is an oracle fixture
for checking the harness, not an analysis of the data. The fixture tests verify
that those published answers pass; they make no claim about model competence.

## Compute the maize reference from the data

This implementation follows the calculation published in the maize task notes,
using only the standard library. It hashes the supplied archive, reads the site
and evidence tables, filters confidence/decoys/contaminants, aligns all supporting
GG positions to the first sequence window, and removes only peptide-terminal-only
calls outside the protein terminus. Mixed internal/terminal evidence and genuine
protein-terminal sites remain. No expected count is embedded in the analysis.

```sh
.venv/bin/python scripts/maize_reference.py \
  sample_evals/eval-243826/environment/task_data/maxquant-output.zip \
  --output outputs/maize-reference
.venv/bin/python scripts/sample_validation.py grade eval-243826 \
  outputs/maize-reference/analysis_output.json --output outputs/maize-reference-grade
```

The outputs include the submitted answer, `site_evidence.csv` with a decision for
each confident site, and `analysis_report.json` with the input hash, filtering
counts, mixed/terminal evidence counts and unmatched evidence. Missing evidence
IDs, duplicate referenced evidence IDs, malformed modification strings or missing
columns stop the analysis. Unmatched alignments are reported; they are not proof
of an invalid site and are not silently excluded.

The published archive at upstream revision
`ee126e3eec9c80146c4c140024aa61e837f70b4d` has Git blob ID
`2729a8ae57033860e3222b0e1397c6d6a81a473b` and SHA-256
`51e7e5e3bba1ea2846f6bf284538ec658b2f343b5902efd9441c92e3f1afd84e`.
It produces 1,876 confident non-decoy/non-contaminant rows, excludes 108,
and retains 1,768. Three protein-terminal sites and 35 mixed-evidence sites remain.
The two answers are SUS3 `[K537]` and AOS `[K245,K252,K301,K320]`.
There are 291 unmatched evidence alignments, but no site lacks every matched
alignment. These counts are a reproduction of the task's reference rule, not a
new independently established biological ground truth.

No spectra or search FASTA are supplied. The cleavage constraint and first-window
choice inherit the authors' assumptions. This tool does not resolve rare cleavage
exceptions or prove which internal lysine should receive an ambiguous remnant.
Other scientifically defensible routes may still pass the existing tolerances.

## Compute the contaminant reference from the peptide table

The contaminant reference uses only the Python standard library. It computes
the four routes documented in `eval-238356/tests/task.json`: score≥40 or PEP<0.01,
crossed with dropping or reassigning the challenged TEAESWYQTK MS1 feature. The
answer is the midpoint of each condition's minimum and maximum across those
routes, rounded to one decimal. Porcine trypsin is ranked using the supplied
aggregate intensity over score-filtered contaminant assignments.

```sh
.venv/bin/python scripts/contaminant_reference.py \
  sample_evals/eval-238356/environment/task_data/modificationSpecificPeptides.txt \
  --output outputs/contaminant-reference
.venv/bin/python scripts/sample_validation.py grade eval-238356 \
  outputs/contaminant-reference/analysis_output.json --output outputs/contaminant-grade
```

The published table gives **6.1%, 9.3%, 7.8%, 5.2%** for 128C, 132C, 4IEA and
DMSO, and top contaminant **P00761**. There are 5,512 peptide rows; 237 pass the
score cut and 268 pass the PEP cut. Outputs include all four unrounded sensitivity
routes, their ranges, an unfiltered baseline and a PEP-filtered baseline that
keeps the challenged feature, plus a row-level `peptide_evidence.csv`.

The deliberately permissive export has **840 PEP values above one** (maximum
270.61); none pass the score≥40 route. The implementation reports these values
and preserves the authored numeric filters, without clamping them or claiming
they are calibrated probabilities. The score cut is a dataset-specific reference
variant, not a general replacement for target-decoy FDR. Feature reassignment
follows the authors' interpretation; this script does not independently rescore
spectra or prove the competing peptide identity. Technical injections are summed
within conditions rather than treated as biological replicates.

Duplicate headers, missing runs, ambiguous top groups, invalid intensities,
duplicate row IDs, a missing/duplicate challenged feature, and zero signal stop
the reference. Large evidence-ID fields in the original export are supported.
The input hash is computed from the same byte snapshot that is analyzed.

## Compute the single-worm reference from per-animal intensities

The worm implementation needs NumPy, Pandas and SciPy. A small dedicated lock
allows scientific analysis without installing the full verifier SDK:

```sh
uv venv --python 3.13.14 .reference-venv
uv pip sync --python .reference-venv/bin/python scripts/reference-requirements.lock
.reference-venv/bin/python scripts/worm_reference.py \
  sample_evals/eval-228964/environment/task_data/proteinGroups.txt \
  --design sample_evals/eval-228964/environment/task_data/experimentalDesignTemplate.txt \
  --output outputs/worm-reference
.venv/bin/python scripts/sample_validation.py grade eval-228964 \
  outputs/worm-reference/analysis_output.json --output outputs/worm-grade
```

The reference selects C. elegans groups excluding reverse, contaminant and
E. coli-associated groups. Zero intensities are missing. Each animal's intensity
is divided by its total selected worm signal before log2 transformation. Groups
must be observed in at least six of ten animals in each condition; unpaired Welch
tests and Benjamini–Hochberg correction follow. No imputation is performed.

The published data produce **180 decreased groups**, **101 increased**, and
Q19680 log2 fold change **−1.6309339513**. Of 2,531 worm groups, 2,024 qualify for
testing; 1,524 are observed in all twenty animals. Median log2 fold change is
−0.0958165610. The experimental design has twenty biological replicates across
two groups, with repeated injections already aggregated in the supplied table.
Matching W-index labels do not imply paired animals.

`protein_evidence.csv` contains coverage, fold changes, p-values and q-values;
`animal_evidence.csv` contains signal totals, detection counts and injection
counts; `coverage_exclusions.csv` lists groups outside the testing panel. Both
the table and design are hashed from their analyzed byte snapshots. Duplicate
table/design headers, ambiguous identifiers, invalid intensities or flags,
nonpositive sample totals, insufficient coverage, absent target, and non-finite
Welch p-values stop the calculation rather than manufacturing an answer.

This is one authored normalization route, not a universal instruction to remove
global biological shifts. Injection aggregation is inherited from the deposited
table, and the script does not reconstruct raw-spectrum intensities. SciPy's BH
implementation was compared with the authors' original Statsmodels calculation:
all 2,024 q-values and fold changes agree within floating-point precision. The
four contaminant sensitivity routes also agree exactly with the original snippet.

The complete suite now includes generated-answer tests for these two references:
each real analysis result passes both the unchanged host grader and isolated
verifier. Set `PROTEOMICS_CONTAMINANT_TABLE`, `PROTEOMICS_WORM_TABLE` and
`PROTEOMICS_WORM_DESIGN` to the paths above, alongside the Docker and maize flags.
All 59 methods passed with these inputs enabled on Linux. GitHub Actions has not
been run; its workflow enables the same real-data checks.

## Run the separate verifier with networking disabled

On a Linux Docker host with cgroup v2, install the locked dependencies above and
explicitly pull the pinned Python image once. Then run:

```sh
docker pull python@sha256:9662417aace5ae7b8e2609cce472b72a8958e134ba372808abe9cc1a0c0125e6
.venv/bin/python scripts/isolated_verifier.py eval-243826 answer.json \
  --vendor-site-packages .venv/lib/python3.13/site-packages \
  --output outputs/isolated-maize
```

The runner executes the unchanged `tests/test.sh`, with the published verifier
code and Linux Python 3.13 dependencies mounted read-only. It checks all 70
`latch_eval_tools` Python files against the vendored wheel before execution.
Validation never automatically pulls an image. The container has no network,
a read-only root, no effective capabilities, no new privileges, one CPU, 4 GiB
memory and 128 processes. A runtime probe verifies interfaces and cgroup limits;
its failure stops grading. Only temporary storage and output logs are writable.

Rootless Docker needs a different container UID: container root maps to the
unprivileged daemon owner, while the host UID would map to a subordinate UID and
could not write the mounted logs. The runner detects this; on rootful Docker it
uses the caller's host UID/GID. It does not grant extra capabilities or change
host directory permissions. Every uniquely named container is removed in a
`finally` block, including after failed grading. Cleanup commands have short
timeouts; an unavailable daemon is reported as cleanup-unverified, not absence.

Outputs include `summary.json`, original grader artifacts, immutable image and
source identities, `container-config.json`, and `logs/runtime-probe.json`. Strict
success and diagnostic reward remain separate. Malformed JSON fails the original
verifier and is reported as `execution_error`, with no diagnostic reward. This
differs intentionally from the host wrapper's early `invalid_answer` classification.

Enable the real Docker contract tests explicitly:

```sh
PROTEOMICS_RUN_DOCKER_TESTS=1 \
PROTEOMICS_VENDOR_SITE_PACKAGES=.venv/lib/python3.13/site-packages \
PROTEOMICS_MAIZE_ARCHIVE=sample_evals/eval-243826/environment/task_data/maxquant-output.zip \
  .venv/bin/python -m unittest discover -s tests -v
```

The integration methods perform seven container executions: three original
oracles, wrong count, K126 veto, accepted K124 relocation and malformed JSON.
Unit tests additionally check vendor integrity, immutable-image requirements,
rootless mapping and cleanup failure/uncertain-create behavior. CI explicitly
pulls the pinned image and enables this same suite. GitHub Actions itself has
not been executed as part of this local contribution.

## Run a full Harbor oracle trial

Harbor 0.28.0 accepts the published schema 1.4. On the existing amd64 Linux Docker
host, the following completed the original maize sample with no model calls:

```sh
uv venv --python 3.13.14 .harbor-venv
uv pip install --python .harbor-venv/bin/python harbor==0.28.0
.harbor-venv/bin/harbor lint sample_evals/eval-243826 --json
.harbor-venv/bin/harbor run --path sample_evals/eval-243826 --agent oracle \
  --n-concurrent 1 --max-retries 0 --jobs-dir outputs/harbor \
  --job-name maize-oracle
```

Use a complete checkout with the task data present. The sample's agent image is
large (about 2.8 GiB compressed at verification), and the published config requests
substantial CPU/RAM/storage. The original oracle trial took 5m04s and completed
with one trial, zero exceptions and reward 1.0. It verifies the harness path using
an answer-writing oracle, not scientific reasoning or private benchmark accuracy.
The original task, grader and Dockerfile contents were left unchanged.

A second execution copy changed only the oracle's count from 1768 to 1876. That
full Harbor trial completed with zero exceptions and reward 2/3, while its
`verifier/grader_result.json` records `passed=false`. This directly confirms that
Harbor's reward mean must not be labeled a strict task pass rate. The deliberately
incorrect oracle copy is a runtime fixture, not a change to the released solution.

Default static lint returned no findings. `--select ALL` additionally reported
two unpinned-image warnings and a root-agent warning for the original sample.
These existing configuration warnings were recorded rather than silently patched.
Harbor's model-judged `check`, Hub launch/upload and remote providers were not used.

Follow the sample's `EGRESS.md`; Docker Desktop on macOS may not enforce the same
phase isolation. Full Harbor was verified on Linux only. A complete multi-sample
Harbor run, model evaluation and the private 49-task benchmark remain untested.
If using a model agent, remove only the documented canary line from an execution
copy of `instruction.md`, preserving the original source. Oracle checks do not
consume that instruction as model input. These validation tools never modify
the canary-bearing files.
