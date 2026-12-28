# NovaCart Order & Refund Operations Agent (Google ADK)

> **Public / Synthetic Notice:** This repository is a **100% synthetic educational reference implementation** built with the [Google Agent Development Kit (ADK)](https://google.github.io/adk-docs/). All customers, orders, tracking checkpoints, and policies are fictional and contain zero real customer, proprietary, or secret data.

---

## Problem & Solution

### Problem
Enterprise e-commerce support teams handle high volumes of order status checks, delayed shipment inquiries, cancellations, and refund disputes. Monolithic LLM chatbots frequently suffer from:
- **Policy drift & hallucinations** (issuing refunds past return windows or on final-sale items),
- **Uncontrolled high-stakes mutations** (disbursing large refunds without human sign-off),
- **Context bloat & lost state** across multi-turn conversations,
- **Opaque failures & PII leaks** in logs and long-term memory stores.

### Solution
**NovaCart Order & Refund Operations Agent** (`order_ops_agent`) is a production-grade **ADK-Python multi-agent system** that separates fast read/triage tasks (**Gemini 2.5 Flash**) from high-stakes policy reasoning, financial execution, and adversarial self-evaluation (**Gemini 2.5 Pro**), wrapped in cross-cutting ADK `BasePlugin` guardrails, Human-in-the-Loop (HITL) confirmation stops, persistent SQLite/Cloud SQL/Vertex AI session & memory backends, OpenTelemetry tracing, Cloud DLP PII scrubbing, Terraform IaC, and an automated golden evaluation CI pipeline.

---

## Multi-Agent Architecture

```mermaid
flowchart TD
    U["User / Operator Request"] --> GP["GuardrailsAndPolicyPlugin<br/>(Prompt Injection + Inbound PII Scrub)"]
    GP --> OP["AgentOpsObservabilityPlugin<br/>(OpenTelemetry Spans + Intent/Outcome JSON Logs)"]
    OP --> COORD["order_ops_coordinator<br/>LlmAgent (Gemini 2.5 Flash)<br/>Constitutional System Prompt"]

    COORD --> PAR["parallel_order_research_agent<br/>(ADK ParallelAgent)"]
    PAR --> ODA["order_data_analyst<br/>(Flash) lookup_order_details,<br/>search_customer_order_history,<br/>retrieve_customer_preferences"]
    PAR --> SLA["shipment_logistics_analyst<br/>(Flash) check_shipment_tracking_status"]

    COORD --> SEQ["refund_resolution_pipeline<br/>(ADK SequentialAgent)"]
    SEQ --> POL["policy_compliance_evaluator<br/>(Gemini 2.5 Pro)<br/>evaluate_refund_eligibility,<br/>calculate_refund_breakdown"]
    POL --> EXE["refund_action_executor<br/>(Gemini 2.5 Pro)<br/>issue_customer_refund (HITL >= $100),<br/>cancel_pending_order (HITL >= $150)"]

    COORD --> LOOP["quality_assurance_loop<br/>(ADK LoopAgent, max_iterations=2)"]
    LOOP --> DFT["response_drafter<br/>(Gemini 2.5 Flash)"]
    DFT --> CRT["response_self_critic<br/>(Gemini 2.5 Pro, SelfEvalVerdict)<br/>escalate=True when approved"]

    COORD --> ESC["escalation_specialist_agent<br/>(Gemini 2.5 Pro)<br/>create_urgent_escalation_ticket"]

    EXE -. "Pause / Resume" .-> HITL["Human Operator Confirmation<br/>(ADK ResumabilityConfig + ToolConfirmation)"]
    OP -. "Non-blocking Queue" .-> AMEM["AsyncMemoryConsolidator<br/>(PII Redaction -> SqliteMemoryService /<br/>VertexAiMemoryBankService)"]
    COORD <--> DB["Persistent Session State<br/>(DatabaseSessionService: SQLite / Cloud SQL /<br/>VertexAiSessionService)"]
```

---

## AgentOps Code Review Matrix Traceability (95 / 95)

| Category | Criterion | Implementation Evidence |
| --- | --- | --- |
| **1. Tool & Interface Design** | Comprehensive Tool Docstrings | Google-style docstrings with purpose, `Args`, and `Returns` on every tool in [`order_ops_agent/tools/`](order_ops_agent/tools/) (enforced by [`tests/test_tools_and_schemas.py`](tests/test_tools_and_schemas.py)). |
| | Descriptive Naming | Specific verb-noun tools: `lookup_order_details`, `search_customer_order_history`, `check_shipment_tracking_status`, `evaluate_refund_eligibility`, `calculate_refund_breakdown`, `issue_customer_refund`, `cancel_pending_order`, `create_urgent_escalation_ticket`, `retrieve_customer_preferences`, `schedule_customer_memory_consolidation`. |
| | Explicit JSON Schemas | Strict Pydantic v2 `extra="forbid"` input/output schemas + `export_all_json_schemas()` in [`order_ops_agent/schemas/models.py`](order_ops_agent/schemas/models.py) and `output_schema=SelfEvalVerdict` on `response_self_critic`. |
| | Guided Error Handling | Every tool returns structured `ToolErrorResponse` (`error_code`, `recovery_instructions`, `suggested_next_tool`, `retryable`) instead of crashing, paired with ADK `ReflectAndRetryToolPlugin` and `AgentOpsObservabilityPlugin.on_tool_error_callback`. |
| **2. Context & Memory** | Robust System Instructions | Constitutional prompt (`GLOBAL_CONSTITUTION`) + role-scoped instructions in [`order_ops_agent/prompts.py`](order_ops_agent/prompts.py). |
| | History Compaction | Native ADK `EventsCompactionConfig` (`LlmEventSummarizer`, `compaction_interval=4`, `token_threshold=4000`, `overlap_size=1`), `ContextCacheConfig`, and `ContextFilterPlugin` configured on `App` in [`order_ops_agent/agent.py`](order_ops_agent/agent.py). |
| | Persistent Session State | `DatabaseSessionService` (async SQLite locally, Cloud SQL PostgreSQL in GCP) + `VertexAiSessionService` option, plus `SqliteMemoryService` (FTS) / `VertexAiMemoryBankService` in [`order_ops_agent/memory/session_factory.py`](order_ops_agent/memory/session_factory.py). |
| | Async Memory Operations | Non-blocking `asyncio.Queue` background worker (`AsyncMemoryConsolidator`) in [`order_ops_agent/memory/async_consolidator.py`](order_ops_agent/memory/async_consolidator.py), triggered via `after_run_callback` and `schedule_customer_memory_consolidation`. |
| **3. Orchestration & Logic** | Multi-Agent Patterns | Non-monolithic ADK hierarchy: Coordinator (`LlmAgent`) + `ParallelAgent` + `SequentialAgent` + `LoopAgent` + Escalation Specialist in [`order_ops_agent/agent.py`](order_ops_agent/agent.py). |
| | Strategic Model Routing | `ModelRouter` in [`order_ops_agent/config.py`](order_ops_agent/config.py) routes fast triage/lookups/drafting/compaction to `gemini-2.5-flash` and policy reasoning/financial execution/self-critique to `gemini-2.5-pro`. |
| | Guardrails & Policy Plugins | `GuardrailsAndPolicyPlugin(BasePlugin)` in [`order_ops_agent/plugins/guardrails.py`](order_ops_agent/plugins/guardrails.py) enforces prompt-injection blocking, PII scrubbing, hard refund caps, and outbound leak checks, alongside `response_self_critic`. |
| | Human-in-the-Loop Hooks | ADK `ResumabilityConfig(is_resumable=True)` + declarative `FunctionTool(issue_customer_refund, require_confirmation=requires_refund_human_confirmation)` (>= $100 or fraud/override) AND programmatic `tool_context.request_confirmation(...)` in `cancel_pending_order` (>= $150) inside [`order_ops_agent/tools/action_tools.py`](order_ops_agent/tools/action_tools.py). |
| **4. Observability & Tracing** | Structured JSON Logging | `structlog` JSON pipeline with ISO UTC timestamps, Cloud Logging `severity`, and trace correlation in [`order_ops_agent/observability/logging.py`](order_ops_agent/observability/logging.py). |
| | Intent vs. Outcome Capture | Paired `event_type="agent_intent"` (pre-execution) and `event_type="agent_outcome"` (post-execution with `intent_matched` and `latency_ms`) sharing a `correlation_id` in [`order_ops_agent/plugins/observability_plugin.py`](order_ops_agent/plugins/observability_plugin.py). |
| | Distributed Tracing | OpenTelemetry `TracerProvider` (`CloudTraceSpanExporter` / Console / InMemory) in [`order_ops_agent/observability/tracing.py`](order_ops_agent/observability/tracing.py) + `AutoTracingPlugin` + nested request/agent/model/tool spans. |
| | PII Redaction | Two-stage `PiiRedactor` integrating Google Cloud DLP (`google-cloud-dlp`) + deterministic regex scrubbing in [`order_ops_agent/observability/pii_redactor.py`](order_ops_agent/observability/pii_redactor.py), applied to both logs and async memory persistence. |
| **5. Infrastructure & CI/CD** | Automated Evaluation Suites | ADK-schema golden dataset [`evals/golden_dataset.evalset.json`](evals/golden_dataset.evalset.json), [`evals/test_config.json`](evals/test_config.json), CI regression runner [`evals/run_evals.py`](evals/run_evals.py), full `pytest` suite in [`tests/`](tests/), and GitHub Actions workflow [`.github/workflows/ci.yml`](.github/workflows/ci.yml). |
| | Infrastructure as Code | Terraform configuration in [`terraform/`](terraform/) provisioning GCP APIs, least-privilege IAM Service Account, Secret Manager, Cloud SQL PostgreSQL, Artifact Registry, and Cloud Run v2, plus [`Dockerfile`](Dockerfile) and `adk deploy` targets in [`Makefile`](Makefile). |
| | Secure Secret Management | `SecretProvider` with Google Cloud Secret Manager (`google-cloud-secret-manager`) in [`order_ops_agent/config.py`](order_ops_agent/config.py), Cloud Run `secret_key_ref` injection in [`terraform/main.tf`](terraform/main.tf), [`.env.example`](.env.example), and static secret-leak assertions in tests. |

---

## Quick Start

### 1. Install Dependencies
```bash
uv venv --python 3.13
uv pip install -e ".[dev]"
cp .env.example .env
# Edit .env with your sandbox GOOGLE_API_KEY or Vertex AI project (never commit .env)
```

### 2. Run Tests, Linter, and Automated Golden Evaluation Suite (Offline / Zero-Key)
```bash
# Lint & security rules
.venv/bin/ruff check order_ops_agent tests evals

# Full unit & integration test suite (all 5 AgentOps categories)
.venv/bin/pytest

# Automated golden dataset regression suite
.venv/bin/python -m evals.run_evals --mode deterministic
```

### 3. Run the Agent Interactively (ADK CLI or Custom Runtime)
```bash
# ADK Interactive CLI
.venv/bin/adk run order_ops_agent

# ADK Web Dev UI (http://localhost:8000)
.venv/bin/adk web --port 8000 .

# Standalone runtime with interactive HITL approve/reject prompt
.venv/bin/novacart-agent --user-id CUST-0202
```

### 4. Run Live ADK Evaluation Suite (Requires Gemini API Key or Vertex AI ADC)
```bash
.venv/bin/adk eval order_ops_agent evals/golden_dataset.evalset.json \
  --config_file_path evals/test_config.json
```

---

## Deployment (IaC & ADK CLI)

### Option A: Terraform + Cloud Run (Recommended for Production)
```bash
cd terraform
cp terraform.tfvars.example terraform.tfvars
# Set your sandbox GCP project_id in terraform.tfvars
terraform init
terraform plan
terraform apply
```

### Option B: ADK CLI Direct Deployment
```bash
# Deploy to Cloud Run
make deploy-cloud-run GOOGLE_CLOUD_PROJECT=your-sandbox-project

# Deploy to Vertex AI Agent Engine
make deploy-agent-engine GOOGLE_CLOUD_PROJECT=your-sandbox-project
```

---

## Synthetic Test Scenarios Included
| Order ID | Customer | Status | Total | Scenario Demonstrated |
| --- | --- | --- | --- | --- |
| `ORD-2026-1001` | `CUST-0101` (Plus) | Delivered (9d ago) | $72.00 | Eligible damaged-item refund **below** $100 HITL threshold (auto-approved) |
| `ORD-2026-1002` | `CUST-0202` (Enterprise) | Delivered (14d ago) | $249.00 | Eligible damaged-item refund **above** $100 threshold (pauses for HITL approval) |
| `ORD-2026-1003` | `CUST-0303` (Standard) | Delivered (84d ago) | $91.00 | Final-sale + past 30d window (policy denial / goodwill escalation) |
| `ORD-2026-1004` | `CUST-0101` (Plus) | Pending | $195.00 | Unshipped high-value order cancellation (pauses for >= $150 HITL confirmation) |
| `ORD-2026-1005` | `CUST-0202` (Enterprise) | Shipped (Delayed) | $120.00 | Parallel order + carrier tracking lookup showing weather delay |
| `ORD-2026-1006` | `CUST-0303` (Standard) | Pending | $50.00 | Unshipped low-value cancellation (auto-approved) |
