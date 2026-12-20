PORTAGE_SRC := portage
PORTAGE_DST := /etc/portage

MANAGED_FILES := make.conf sets.conf smart-live-rebuild.conf
MANAGED_DIRS  := repos.conf env package.env package.mask package.accept_keywords package.use
EXCLUDES      := --exclude='cross-*' --exclude='clang.conf'

.PHONY: help diff apply-dry apply backup pull cpu-flags check

help:
	@echo "Targets:"
	@echo "  make diff       Compare $(PORTAGE_DST) against repo (read-only, no sudo)"
	@echo "  make apply-dry  Preview exact file additions/updates/deletions (no sudo)"
	@echo "  make backup     Archive $(PORTAGE_DST) to /root/portage-backup-*.tar.gz"
	@echo "  make apply      Sync repo -> $(PORTAGE_DST) as root:root (0755/0644)"
	@echo "  make pull       Pull $(PORTAGE_DST) changes & world snapshot back into repo"
	@echo "  make cpu-flags  Refresh portage/package.use/00-cpu-flags via cpuid2cpuflags"
	@echo "  make check      Run emerge pretend world & eix-test-obsolete"

diff:
	@for f in $(MANAGED_FILES); do \
		diff -u "$(PORTAGE_DST)/$$f" "$(PORTAGE_SRC)/$$f" || true; \
	done
	@for d in $(MANAGED_DIRS); do \
		diff -ruN -x 'cross-*' -x 'clang.conf' "$(PORTAGE_DST)/$$d" "$(PORTAGE_SRC)/$$d" || true; \
	done

apply-dry:
	@for f in $(MANAGED_FILES); do \
		rsync -rci --dry-run "$(PORTAGE_SRC)/$$f" "$(PORTAGE_DST)/$$f"; \
	done
	@for d in $(MANAGED_DIRS); do \
		rsync -rci --dry-run --delete $(EXCLUDES) "$(PORTAGE_SRC)/$$d/" "$(PORTAGE_DST)/$$d/"; \
	done

backup:
	@ts=$$(date +%Y%m%d-%H%M%S); \
	backup="/root/portage-backup-$${ts}.tar.gz"; \
	sudo tar -czf "$$backup" -C /etc portage; \
	echo "Backup saved to $$backup"

apply:
	@for f in $(MANAGED_FILES); do \
		sudo rsync -rpci --chown=root:root --chmod=F644 \
			"$(PORTAGE_SRC)/$$f" "$(PORTAGE_DST)/$$f"; \
	done
	@for d in $(MANAGED_DIRS); do \
		sudo mkdir -p "$(PORTAGE_DST)/$$d"; \
		sudo rsync -rpci --delete $(EXCLUDES) \
			--chown=root:root --chmod=D755,F644 \
			"$(PORTAGE_SRC)/$$d/" "$(PORTAGE_DST)/$$d/"; \
	done
	@echo "Applied $(PORTAGE_SRC)/ -> $(PORTAGE_DST)/"

pull:
	@for f in $(MANAGED_FILES); do \
		if [ -f "$(PORTAGE_DST)/$$f" ]; then cp "$(PORTAGE_DST)/$$f" "$(PORTAGE_SRC)/$$f"; fi; \
	done
	@for d in $(MANAGED_DIRS); do \
		if [ -d "$(PORTAGE_DST)/$$d" ]; then \
			rsync -rc $(EXCLUDES) "$(PORTAGE_DST)/$$d/" "$(PORTAGE_SRC)/$$d/"; \
		fi; \
	done
	@cp /var/lib/portage/world world.snapshot
	@git status -s

cpu-flags:
	cpuid2cpuflags > "$(PORTAGE_SRC)/package.use/00-cpu-flags"
	@git diff -- "$(PORTAGE_SRC)/package.use/00-cpu-flags"

check:
	emerge -pvuDN --ask=n --with-bdeps=y @world
	eix-test-obsolete
