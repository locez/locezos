HOST   ?= $(shell hostname)
BINDIR ?= /usr/local/bin
CLI    := ./locezos --host $(HOST)

.PHONY: help install status bloom bloom-dry diff backup pull crossdev crossdev-dry check

help:
	@$(CLI) --help

install:
	@sudo ln -sfn "$(CURDIR)/locezos" "$(BINDIR)/locezos"
	@echo "Installed $(BINDIR)/locezos -> $(CURDIR)/locezos"

status:
	@$(CLI) status

bloom:
	@$(CLI) bloom

bloom-dry:
	@$(CLI) bloom --dry-run

diff:
	@$(CLI) diff

backup:
	@$(CLI) backup

pull:
	@$(CLI) pull

crossdev:
	@$(CLI) crossdev

crossdev-dry:
	@$(CLI) crossdev --dry-run

check:
	@$(CLI) check
