.PHONY: install lint test eval eval-live run web api-server deploy-cloud-run deploy-agent-engine tf-validate

PYTHON ?= .venv/bin/python
PYTEST ?= .venv/bin/pytest
RUFF ?= .venv/bin/ruff
ADK ?= .venv/bin/adk

install:
	uv venv --python 3.13
	uv pip install -e ".[dev]"

lint:
	$(RUFF) check order_ops_agent tests evals

test:
	$(PYTEST)

eval:
	$(PYTHON) -m evals.run_evals --mode deterministic

eval-live:
	$(ADK) eval order_ops_agent evals/golden_dataset.evalset.json --config_file_path evals/test_config.json

run:
	$(ADK) run order_ops_agent

web:
	$(ADK) web --port 8000 .

api-server:
	$(ADK) api_server --host 0.0.0.0 --port 8080 .

deploy-cloud-run:
	$(ADK) deploy cloud_run \
		--project $${GOOGLE_CLOUD_PROJECT:?Set GOOGLE_CLOUD_PROJECT} \
		--region $${GOOGLE_CLOUD_LOCATION:-us-central1} \
		--service_name novacart-order-ops-agent \
		--app_name order_ops_agent \
		order_ops_agent

deploy-agent-engine:
	$(ADK) deploy agent_engine \
		--project $${GOOGLE_CLOUD_PROJECT:?Set GOOGLE_CLOUD_PROJECT} \
		--region $${GOOGLE_CLOUD_LOCATION:-us-central1} \
		--display_name "NovaCart Order Ops Agent" \
		order_ops_agent

tf-validate:
	cd terraform && terraform fmt -check -recursive && terraform init -backend=false && terraform validate
