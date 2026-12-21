HOST   ?= $(shell hostname)
BINDIR ?= /usr/local/bin
CLI    := ./locezos --host $(HOST)

.PHONY: help install card status bloom bloom-dry weave weave-world prune diff gather seal crossdev crossdev-dry check

help:
	@$(CLI) --help

install:
	@sudo ln -sfn "$(CURDIR)/locezos" "$(BINDIR)/locezos"
	@echo "Installed $(BINDIR)/locezos -> $(CURDIR)/locezos"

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
