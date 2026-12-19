PY ?= python
export PYTHONPATH := src

.PHONY: install test demo serve
install:
	$(PY) -m pip install -r requirements-dev.txt
test:
	$(PY) -m pytest
demo:   ## synthetic demo on http://127.0.0.1:8100 (prints a link with a temporary key)
	DEMO_MODE=1 $(PY) -m uvicorn bookkeeper.api.app:app --host 127.0.0.1 --port 8100
serve:  ## needs AUDIT_SALT and AUDIT_KEY (16+ chars) and keys in artifacts/api_keys.json
	$(PY) -m uvicorn bookkeeper.api.app:app --host 0.0.0.0 --port 8100
