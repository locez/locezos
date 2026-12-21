HOST   ?= $(shell hostname)
BINDIR ?= /usr/local/bin
CLI    := ./locezos --host $(HOST)

.PHONY: help install status bloom bloom-dry diff diff-etc \
	apply apply-dry apply-all apply-etc apply-etc-dry \
	check-services apply-services check-eselect apply-eselect \
	crossdev crossdev-dry backup pull check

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

apply-all:
	@$(CLI) apply all

apply:
	@$(CLI) apply portage

apply-dry:
	@$(CLI) apply portage --dry-run

apply-etc:
	@$(CLI) apply etc

apply-etc-dry:
	@$(CLI) apply etc --dry-run

diff:
	@$(CLI) diff portage

diff-etc:
	@$(CLI) diff etc

check-services:
	@$(CLI) apply services --dry-run

apply-services:
	@$(CLI) apply services

check-eselect:
	@$(CLI) apply eselect --dry-run

apply-eselect:
	@$(CLI) apply eselect

crossdev:
	@$(CLI) crossdev

crossdev-dry:
	@$(CLI) crossdev --dry-run

backup:
	@$(CLI) backup

pull:
	@$(CLI) pull

check:
	@$(CLI) check
