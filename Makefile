# Targets without arguments only. Anything with options: `uv run bayline <cmd> --help`.
WORLD_IMAGE ?= bayline-world:1.0
.PHONY: test lgate image build gate criteria status

test:
	uv run pytest -q

lgate:
	uv run bayline lgate

image:
	docker build -q -f world/Dockerfile -t $(WORLD_IMAGE) .

build: image
	uv run bayline build --world-image $(WORLD_IMAGE)

gate: build
	uv run bayline gate -n 6

criteria status:
	uv run bayline criteria

ESIM_TASKS := buy-japan-esim,verify-japan-esim,buy-esim-with-fees
ESIM_IMAGE := solodot-bayline-esim:0.2
ESIM_JOB ?= jobs/esim-pilot
TASK ?= buy-japan-esim
CODEX_MODEL ?= gpt-6.2-sol

.PHONY: esim-check esim-build esim-demo esim-tools esim-preflight esim-image esim-gate esim-browser esim-pilot esim-models esim-report esim-hosted-check esim-live

esim-check:
	uv run --frozen bayline lint
	uv run --frozen bayline lgate --only replace-broken-kettle,$(ESIM_TASKS)
	uv run --frozen pytest -q tests/test_esim*.py

esim-build:
	uv run --frozen bayline build --only $(ESIM_TASKS) --world-image $(ESIM_IMAGE)

esim-image:
	docker build -q -f world/Dockerfile -t $(ESIM_IMAGE) .

esim-gate: esim-build esim-image
	PATH="$(CURDIR)/.venv-harbor/bin:$$PATH" uv run --frozen bayline gate --only $(ESIM_TASKS) -n 2
	PATH="$(CURDIR)/.venv-harbor/bin:$$PATH" uv run --frozen bayline gate --only $(ESIM_TASKS) -n 2 --determinism

esim-browser:
	.venv-harbor/bin/python -m experiments.esim.harbor_browser $(TASK)

esim-demo:
	uv run --frozen python -m bayline.esim_demo --task $(TASK) $(DEMO_ARGS)

esim-tools:
	uv venv --allow-existing --python 3.12 .venv-harbor
	uv pip install --python .venv-harbor/bin/python -r examples/esim-smol-notte/requirements.txt
	npm install --prefix .venv-harbor --no-save --no-fund --no-audit @playwright/mcp@0.0.87

esim-preflight:
	.venv-harbor/bin/harbor plugins list
	.venv-harbor/bin/python scripts/esim_preflight.py
	.venv-harbor/bin/python -m unittest -q tests.test_muse_host tests.test_muse_buyer

esim-pilot:
	uv run --frozen python -m experiments.esim.run --out $(ESIM_JOB)

.PHONY: esim-codex esim-muse esim-smol
esim-muse:
	.venv-harbor/bin/python -m experiments.esim.muse --out $(ESIM_JOB)/development --task $(TASK)

esim-models:
	.venv-harbor/bin/python -m experiments.esim.muse --out $(ESIM_JOB)/agents --jobs 2 --matrix

esim-codex:
	uv run --frozen python -m experiments.esim.agent_run --out $(ESIM_JOB)/codex --model $(CODEX_MODEL) --jobs 3 --matrix

esim-smol: esim-image
	mkdir -p $(ESIM_JOB)
	docker image save --output $(ESIM_JOB)/world.tar $(ESIM_IMAGE)
	.venv-harbor/bin/python scripts/esim_smol.py $(ESIM_JOB)/world.tar

esim-report:
	uv run --frozen python reports/esim_report.py --input $(ESIM_JOB)/runs.json $(if $(wildcard $(ESIM_JOB)/agents),--agents $(ESIM_JOB)/agents) $(if $(wildcard $(ESIM_JOB)/codex),--comparison $(ESIM_JOB)/codex) --output $(ESIM_JOB)/report.html

esim-hosted-check:
	uv run --frozen python examples/esim-smol-notte/run.py smoke --task $(TASK)

ESIM_PYTHON_TAR ?= jobs/.esim-images/python312.tar
.PHONY: esim-readback esim-live-https

$(ESIM_PYTHON_TAR):
	mkdir -p "$(@D)"
	docker pull python:3.12-slim
	docker save --output "$@.tmp" python:3.12-slim
	mv "$@.tmp" "$@"

esim-live: $(ESIM_PYTHON_TAR)
	.venv-harbor/bin/python examples/esim-smol-notte/private_run.py --task "$(TASK)" --image "$(ESIM_PYTHON_TAR)"

esim-readback:
	.venv-harbor/bin/python examples/esim-smol-notte/readback.py "jobs/$(JOB)"

esim-live-https:
	PATH="$(CURDIR)/.venv-harbor/node_modules/.bin:$$PATH" .venv-harbor/bin/python examples/esim-smol-notte/run.py live --task $(TASK) --provider meta --origin "$(BAYLINE_BASE_URL)" $(LIVE_ARGS)
