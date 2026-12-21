.PHONY: check check-tools test-tools test-rules test-manifests test-chart test-dashboards test-fixtures test-docs chart package test-package
.DEFAULT_GOAL := check

TOOLS := promtool kubectl jq shellcheck helm
KUSTOMIZE := kubectl kustomize --load-restrictor=LoadRestrictionsNone

check: check-tools test-tools test-rules test-manifests test-chart test-dashboards test-fixtures test-docs

check-tools:
	@missing=""; for t in $(TOOLS); do command -v $$t >/dev/null 2>&1 || missing="$$missing $$t"; done; \
	if [ -n "$$missing" ]; then echo "missing tools:$$missing" >&2; exit 1; fi; \
	echo "all tools present: $(TOOLS)"

test-tools:
	@set -e; files=$$(ls tools/*.sh tests/*.sh 2>/dev/null || true); \
	if [ -n "$$files" ]; then shellcheck $$files; fi; \
	for t in $$(ls tests/test-*.sh 2>/dev/null | grep -v -e test-helm-upgrade -e test-airgap || true); do bash $$t; done; echo "tool tests pass"

test-rules:
	@set -e; files=$$(ls rules/*.rules.yaml rules/agg/*.rules.yaml 2>/dev/null || true); \
	tests=$$(ls rules/tests/*.test.yaml 2>/dev/null || true); \
	if [ -z "$$files" ] && [ -z "$$tests" ]; then echo "no rules yet"; exit 0; fi; \
	if [ -n "$$files" ]; then promtool check rules $$files; else echo "no rules yet"; fi; \
	if [ -n "$$tests" ]; then promtool test rules $$tests; else echo "no rule tests yet"; fi; \
	python3 -I tools/check-alerts.py; \
	python3 -I tools/gen-promql-guide.py | diff -u docs/promql-guide.md - || { \
	  echo "docs/promql-guide.md differs from tools/gen-promql-guide.py output; regenerate" >&2; exit 1; }; \
	echo "docs/promql-guide.md matches the rules"

test-manifests:
	@bash tests/check-manifests.sh

# The Helm chart is generated from the kustomize renders; regenerate after changing manifests/, rules/ or dashboards/.
chart:
	@python3 -I tools/gen-chart.py && echo "regenerated charts/ai-infra-dashboard and examples/airgap/imageset-config.yaml"

test-chart:
	@bash tests/check-chart.sh && bash tests/check-addons-chart.sh

test-dashboards:
	@set -e; files=$$(ls dashboards/*.json 2>/dev/null || true); \
	if [ -z "$$files" ]; then echo "no dashboards yet"; else \
	for f in $$files; do jq empty "$$f"; done; echo "dashboards parse"; fi; \
	if [ -f tests/check-dashboards.sh ]; then bash tests/check-dashboards.sh; fi; \
	bash tests/check-dashboards-serving.sh; \
	gen=$$(mktemp -d); python3 -I tools/gen-dashboards.py "$$gen"; \
	for g in "$$gen"/*.json; do diff -u "dashboards/$${g##*/}" "$$g" || { \
	  echo "dashboards/$${g##*/} differs from tools/gen-dashboards.py output; regenerate" >&2; exit 1; }; done; \
	rm -r "$$gen"; echo "generated dashboards match tools/gen-dashboards.py"

test-fixtures:
	@bash tests/check-fixtures.sh >/dev/null || bash tests/check-fixtures.sh

test-docs:
	@bash tests/check-doc-links.sh

package:
	@bash scripts/build-package.sh
	@bash tests/check-package.sh

test-package:
	@bash tests/check-package.sh
