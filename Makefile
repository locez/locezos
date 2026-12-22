NAME      ?= locezos
HOST      ?= $(shell hostname)
BINDIR    ?= /usr/local/bin
SKILLSDIR ?= $(HOME)/.gemini/config/skills
SUDO      := $(shell [ $$(id -u) -eq 0 ] || echo sudo)
CLI       := ./bin/locezos --host $(HOST)

.PHONY: help install install-skills completions test lint mixins card status bloom bloom-dry weave weave-world prune diff gather seal crossdev crossdev-dry check verify context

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
	@if [ -d /usr/share/bash-completion/completions ] || command -v bash >/dev/null 2>&1; then \
		$(SUDO) mkdir -p /usr/share/bash-completion/completions; \
		./bin/locezos completions bash --name "$(NAME)" | $(SUDO) tee "/usr/share/bash-completion/completions/$(NAME)" >/dev/null; \
	fi
	@if [ -d /usr/share/zsh/site-functions ] || command -v zsh >/dev/null 2>&1; then \
		$(SUDO) mkdir -p /usr/share/zsh/site-functions; \
		./bin/locezos completions zsh --name "$(NAME)" | $(SUDO) tee "/usr/share/zsh/site-functions/_$(NAME)" >/dev/null; \
	fi
	@echo "Installed $(BINDIR)/$(NAME) -> $(CURDIR)/bin/locezos (with fish/bash/zsh completions)"

install-skills:
	@mkdir -p "$(SKILLSDIR)"
	@ln -sfn "$(CURDIR)/skills/locezos" "$(SKILLSDIR)/locezos"
	@ln -sfn "$(CURDIR)/skills/locezos-garden" "$(SKILLSDIR)/locezos-garden"
	@echo "Installed AI skills -> $(SKILLSDIR)/{locezos,locezos-garden}"

verify:
	@$(CLI) verify

context:
	@$(CLI) context --json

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
