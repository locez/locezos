NAME   ?= locezos
HOST   ?= $(shell hostname)
BINDIR ?= /usr/local/bin
SUDO   := $(shell [ $$(id -u) -eq 0 ] || echo sudo)
CLI    := ./bin/locezos --host $(HOST)

.PHONY: help install completions test lint mixins card status bloom bloom-dry weave weave-world prune diff gather seal crossdev crossdev-dry check

help:
	@$(CLI) --help

completions:
	@./bin/locezos completions fish --name locezos --write

test:
	@PYTHONPATH=src python3 -m unittest discover -s tests -v

lint:
	@$(CLI) lint --strict

mixins:
	@$(CLI) mixins

install:
	@$(SUDO) ln -sfn "$(CURDIR)/bin/locezos" "$(BINDIR)/$(NAME)"
	@if [ -d /etc/fish/completions ] || command -v fish >/dev/null 2>&1; then \
		$(SUDO) mkdir -p /etc/fish/completions; \
		./bin/locezos completions fish --name "$(NAME)" | $(SUDO) tee "/etc/fish/completions/$(NAME).fish" >/dev/null; \
	fi
	@echo "Installed $(BINDIR)/$(NAME) -> $(CURDIR)/bin/locezos"

card:
	@$(CLI) card

status:
	@$(CLI) status

bloom:
	@$(CLI) bloom

bloom-dry:
	@$(CLI) bloom --dry-run

weave:
	@$(CLI) weave

weave-world:
	@$(CLI) weave world

prune:
	@$(CLI) prune

diff:
	@$(CLI) diff

gather:
	@$(CLI) gather

seal:
	@$(CLI) seal

crossdev:
	@$(CLI) crossdev

crossdev-dry:
	@$(CLI) crossdev --dry-run

check:
	@$(CLI) check
