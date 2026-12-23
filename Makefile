# Developer and CI entry points. CI (.github/workflows) installs the tools and calls these targets, so
# a green `make check` locally means the same checks pass in CI (plans aside).
SHELL := bash
.SHELLFLAGS := -euo pipefail -c
.DEFAULT_GOAL := help
MAKEFLAGS += --no-print-directory

# Terraform or OpenTofu; both are supported (Fabric v61 needs >= 1.12.2).
TF ?= $(shell command -v terraform >/dev/null 2>&1 && echo terraform || echo tofu)
PYTHON ?= python3
ENV ?= prod

ENV_DIR := infra/envs/$(ENV)
MODULES := $(sort $(wildcard infra/modules/*))
ROOTS := $(ENV_DIR)/1-project $(ENV_DIR)/2-cluster $(ENV_DIR)/3-bootstrap
FAST_STAGES := 0-org-setup 2-networking 2-project-factory
STATE_BUCKET = $(shell sed -n 's/^bucket *= *"\([^"]*\)".*/\1/p' $(ENV_DIR)/backend.hcl)

CONFIGURE := $(PYTHON) foundation/scripts/configure.py

# The cluster the layer targets work on: the key of its [clusters.<key>] table in config.toml, as in
# make plan-2-cluster CLUSTER=prod. Optional while config.toml has a single cluster. Each cluster's layers keep
# their state under gke-platform/<key>/ in the state bucket.
CLUSTERS = $(shell $(CONFIGURE) --clusters)
CLUSTER ?= $(if $(word 2,$(CLUSTERS)),,$(CLUSTERS))
CLUSTER_CHECK = $(if $(and $(filter $(CLUSTERS),$(CLUSTER)),$(if $(word 2,$(CLUSTER)),,one)),,$(error \
	CLUSTER='$(CLUSTER)': set CLUSTER to one of the clusters in config.toml: $(CLUSTERS)))
STATE_PREFIX = gke-platform/$(CLUSTER)
PLAN_FILE = $(CLUSTER).tfplan

# Per-layer arguments for plan-<layer>. 1-project (standalone mode) has its own tfvars, a copy of
# <key>.tfvars.example; 2-cluster reads the cluster's toggles; 3-bootstrap reads 2-cluster's outputs from the
# state bucket.
LAYER_ARGS_1-project = -var-file=$(CLUSTER).tfvars
LAYER_ARGS_2-cluster = -var-file=../clusters/$(CLUSTER).tfvars
LAYER_ARGS_3-bootstrap =
PLAN_ARGS ?=

.PHONY: help configure fmt fmt-check lint validate test-tf test-py render kubeconform test-upstream test check \
	validate-foundation test-foundation fabric fabric-update fabric-check clusters

help: ## List targets
	@grep -E '^[a-zA-Z0-9_%-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-22s %s\n", $$1, $$2}'

configure: ## Check config.toml and write its values to the files that use them
	$(CONFIGURE)

fmt: ## Format this repository's Terraform code (never Fabric's)
	$(TF) fmt -recursive infra

fmt-check: ## Fail on unformatted Terraform code
	$(TF) fmt -check -recursive -diff infra

lint: fabric ## tflint every module and root module
	tflint --init --config "$(CURDIR)/.tflint.hcl"
	for dir in $(MODULES) $(ROOTS); do \
	  echo "== $$dir"; tflint --chdir "$$dir" --config "$(CURDIR)/.tflint.hcl"; \
	done

validate: fabric ## Validate every module and root module (no backend)
	for dir in $(MODULES) $(ROOTS); do \
	  echo "== $$dir"; \
	  $(TF) -chdir="$$dir" init -backend=false -input=false >/dev/null; \
	  $(TF) -chdir="$$dir" validate; \
	done

test-tf: ## Module tests with mocked providers
	for dir in $(MODULES); do \
	  echo "== $$dir"; \
	  $(TF) -chdir="$$dir" init -backend=false -input=false >/dev/null; \
	  $(TF) -chdir="$$dir" test; \
	done

test-py: fabric ## pytest: platform chart, components, foundation data (offline)
	$(PYTHON) -m pytest -m "not upstream"

render: ## Render every toggle combination, upstream charts included, into .render/
	$(PYTHON) ci/render.py --upstream

kubeconform: render ## Validate the rendered manifests against Kubernetes and CRD schemas
	PYTHON=$(PYTHON) ci/validate.sh

test-upstream: render fabric ## pytest checks on the upstream renders (images, Pod Security, chart quirks)
	$(PYTHON) -m pytest -m upstream

test: test-tf test-py ## All offline tests

check: fmt-check lint validate test kubeconform test-upstream fabric-check validate-foundation test-foundation ## Everything CI runs, plans aside

validate-foundation: fabric ## Validate the FAST stages this repository uses
	for stage in $(FAST_STAGES); do \
	  dir=foundation/fabric/fast/stages/$$stage; echo "== $$dir"; \
	  $(TF) -chdir="$$dir" init -backend=false -input=false >/dev/null; \
	  $(TF) -chdir="$$dir" validate; \
	done

test-foundation: fabric ## Apply the FAST stages with this repository's data and mocked providers
	ci/test-foundation.sh $(TF)

fabric: ## Fetch the Fabric submodule at its recorded commit, if it is not there yet
	@foundation/scripts/fabric.sh

fabric-update: ## Move Fabric to a release (TAG=vX.Y.Z, default: the tag in .gitmodules)
	foundation/scripts/fabric.sh --update $(TAG)

fabric-check: ## Fail unless Fabric is the release .gitmodules names, unmodified
	foundation/scripts/fabric.sh --check

# Layer targets are pattern rules, so they run their commands inline rather than chaining (make would
# treat a chained init-<layer> as an intermediate file). -reconfigure: the layer's folder is shared by every
# cluster, and each init points it at one cluster's state.
INIT_LAYER = $(CLUSTER_CHECK)$(TF) -chdir=$(ENV_DIR)/$* init -input=false -reconfigure \
	-backend-config=../backend.hcl -backend-config=prefix=$(STATE_PREFIX)/$*
LAYER_ENV = TF_VAR_state_bucket="$(STATE_BUCKET)" TF_VAR_cluster_state_prefix="$(STATE_PREFIX)/2-cluster"

init-1-project plan-1-project: fabric # its modules come from there

init-%: ## Init a layer with the cluster's state: make init-2-cluster [CLUSTER=<key>]
	$(INIT_LAYER)

plan-%: ## Init and plan a layer into <key>.tfplan: make plan-2-cluster [CLUSTER=<key>] [PLAN_ARGS=-lock=false]
	$(CONFIGURE) --check
	$(INIT_LAYER)
	$(LAYER_ENV) $(TF) -chdir=$(ENV_DIR)/$* plan -input=false $(LAYER_ARGS_$*) $(PLAN_ARGS) -out=$(PLAN_FILE)

apply-%: ## Apply the plan saved by plan-<layer>: make apply-2-cluster [CLUSTER=<key>]
	$(CLUSTER_CHECK)$(LAYER_ENV) $(TF) -chdir=$(ENV_DIR)/$* apply -input=false $(PLAN_FILE)

clusters: ## Print each cluster's key, one per line
	@$(CONFIGURE) --clusters
