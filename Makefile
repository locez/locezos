NAME      ?= locezos
HOST      ?= $(shell hostname)
BINDIR    ?= /usr/local/bin
SKILLSDIR ?=
SUDO      := $(shell [ $$(id -u) -eq 0 ] || echo sudo)
CLI       := ./bin/locezos --host $(HOST)

.PHONY: help install install-skills _install-skills-auto completions test bench lint mixins card status bloom bloom-dry bloom-diff weave weave-world prune diff gather seal crossdev crossdev-dry check verify context wish distill awaken awaken-dry rings rewind veil amber bouquet

help:
	@$(CLI) --help

completions:
	@./bin/locezos completions fish --name locezos --write

test:
	@PYTHONPATH=src python3 -m unittest discover -s tests -v

bench:
	@PYTHONPATH=src python3 tests/bench_perf.py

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
	@$(MAKE) --no-print-directory _install-skills-auto

_install-skills-auto:
	@set -e; \
	if [ -n "$(SKILLSDIR)" ]; then \
		mkdir -p "$(SKILLSDIR)"; \
		ln -sfn "$(CURDIR)/skills/locezos" "$(SKILLSDIR)/locezos"; \
		ln -sfn "$(CURDIR)/skills/locezos-garden" "$(SKILLSDIR)/locezos-garden"; \
		echo "Installed AI skills -> $(SKILLSDIR)/{locezos,locezos-garden}"; \
	else \
		linked=0; \
		for pair in \
			"$(HOME)/.agents:$(HOME)/.agents/skills" \
			"$(HOME)/.claude:$(HOME)/.claude/skills" \
			"$(HOME)/.codex:$(HOME)/.codex/skills" \
			"$(HOME)/.cursor:$(HOME)/.cursor/skills" \
			"$(HOME)/.config/opencode:$(HOME)/.config/opencode/skills" \
			"$(HOME)/.config/merry:$(HOME)/.config/merry/skills" \
			"$(HOME)/.gemini:$(HOME)/.gemini/config/skills"; do \
			root=$${pair%%:*}; dest=$${pair#*:}; \
			if [ -d "$$root" ]; then \
				mkdir -p "$$dest"; \
				ln -sfn "$(CURDIR)/skills/locezos" "$$dest/locezos"; \
				ln -sfn "$(CURDIR)/skills/locezos-garden" "$$dest/locezos-garden"; \
				echo "Installed AI skills -> $$dest/{locezos,locezos-garden}"; \
				linked=1; \
			fi; \
		done; \
		if [ "$$linked" -eq 0 ]; then \
			echo "No local AI agent dir detected (~/.agents, ~/.claude, ~/.codex, ~/.cursor, ~/.config/opencode, ~/.config/merry, ~/.gemini); run 'make install-skills' to install into ~/.agents/skills"; \
		fi; \
	fi

install-skills:
	@$(MAKE) --no-print-directory _install-skills-auto SKILLSDIR="$(or $(SKILLSDIR),$(HOME)/.agents/skills)"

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

bloom-diff:
	@$(CLI) bloom --dry-run --diff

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

wish:
	@$(CLI) wish

distill:
	@$(CLI) distill

awaken:
	@$(CLI) awaken

awaken-dry:
	@$(CLI) awaken --dry-run

rings:
	@$(CLI) rings

rewind:
	@$(CLI) rewind

veil:
	@$(CLI) veil

amber:
	@$(CLI) amber

bouquet:
	@$(CLI) bouquet
