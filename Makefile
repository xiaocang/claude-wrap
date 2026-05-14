PYTHON ?= python3
PIP    ?= $(PYTHON) -m pip

.PHONY: build install test clean

build:
	$(PYTHON) -m build

install:
	$(PIP) install -e .

test:
	$(PYTHON) -m unittest discover -s tests -v

clean:
	rm -rf build dist *.egg-info .pytest_cache
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
