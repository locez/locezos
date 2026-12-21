HOST        ?= $(shell hostname)
HOST_DIR    := hosts/$(HOST)
COMMON_DIR  := hosts/common
REPO_DST    := /var/db/repos/gentoo-config
PORTAGE_DST := /etc/portage
PROFILE_REL := ../../var/db/repos/gentoo-config/profiles/hosts/$(HOST)

EXCLUDES    := --exclude='cross-*' --exclude='clang.conf'

.PHONY: help check-host diff apply-dry backup apply pull check crossdev-dry crossdev

help:
	@echo "Detected HOST=$(HOST) (override with HOST=gentoo or HOST=mortis)"
	@echo ""
	@echo "Targets:"
	@echo "  make apply-dry     Preview sync to $(REPO_DST) and $(PORTAGE_DST) (no sudo)"
	@echo "  make diff          Show unified diff against $(PORTAGE_DST) (no sudo)"
	@echo "  make backup        Archive $(PORTAGE_DST) and /var/lib/portage/world to /root/"
	@echo "  make apply         Sync profile repo, switch make.profile, and sync $(PORTAGE_DST)"
	@echo "  make pull          Pull zz-autounmask changes from $(PORTAGE_DST) back into $(HOST_DIR)"
	@echo "  make crossdev-dry  Preview declared crossdev toolchains for HOST=$(HOST) (no sudo)"
	@echo "  make crossdev      Provision/update declared crossdev toolchains for HOST=$(HOST)"
	@echo "  make check         Run emerge pretend world & eix-test-obsolete"

check-host:
	@test -d "$(HOST_DIR)" || { echo "Error: unknown HOST='$(HOST)' (missing $(HOST_DIR))" >&2; exit 1; }
	@test -d "profiles/hosts/$(HOST)" || { echo "Error: missing profiles/hosts/$(HOST)" >&2; exit 1; }

apply-dry: check-host
	@echo "=== Profile repo -> $(REPO_DST) ==="
	@rsync -rci --dry-run --delete metadata profiles "$(REPO_DST)/" 2>/dev/null || echo "(new repo dir: $(REPO_DST))"
	@echo "=== make.profile -> $(PROFILE_REL) ==="
	@echo "current: $$(readlink $(PORTAGE_DST)/make.profile 2>/dev/null || echo none)"
	@echo "=== $(PORTAGE_DST) (HOST=$(HOST)) ==="
	@rsync -rci --dry-run "$(HOST_DIR)/make.conf" "$(PORTAGE_DST)/make.conf"
	@for f in sets.conf smart-live-rebuild.conf; do \
		if [ -f "$(HOST_DIR)/$$f" ]; then rsync -rci --dry-run "$(HOST_DIR)/$$f" "$(PORTAGE_DST)/$$f"; fi; \
	done
	@rsync -rci --dry-run --delete "$(COMMON_DIR)/repos.conf/" $(if $(wildcard $(HOST_DIR)/repos.conf),"$(HOST_DIR)/repos.conf/",) "$(PORTAGE_DST)/repos.conf/"
	@for d in package.accept_keywords package.use package.mask package.env env; do \
		if [ -d "$(HOST_DIR)/$$d" ]; then \
			rsync -rci --dry-run --delete $(EXCLUDES) "$(HOST_DIR)/$$d/" "$(PORTAGE_DST)/$$d/"; \
		fi; \
	done

diff: check-host
	@diff -u "$(PORTAGE_DST)/make.conf" "$(HOST_DIR)/make.conf" || true
	@for d in package.accept_keywords package.use package.env env; do \
		if [ -d "$(HOST_DIR)/$$d" ]; then \
			diff -ruN -x 'cross-*' -x 'clang.conf' "$(PORTAGE_DST)/$$d" "$(HOST_DIR)/$$d" || true; \
		fi; \
	done

backup:
	@ts=$$(date +%Y%m%d-%H%M%S); \
	backup="/root/portage-backup-$(HOST)-$${ts}.tar.gz"; \
	sudo tar -czf "$$backup" -C / etc/portage var/lib/portage/world; \
	echo "Backup saved to $$backup"

apply: check-host
	@echo "==> 1. Syncing profile repository to $(REPO_DST)"
	@sudo mkdir -p "$(REPO_DST)"
	@sudo rsync -rpci --delete --chown=root:root --chmod=D755,F644 metadata profiles "$(REPO_DST)/"
	@echo "==> 2. Syncing repos.conf (common + $(HOST))"
	@sudo mkdir -p "$(PORTAGE_DST)/repos.conf"
	@sudo rsync -rpci --delete --chown=root:root --chmod=D755,F644 \
		"$(COMMON_DIR)/repos.conf/" $(if $(wildcard $(HOST_DIR)/repos.conf),"$(HOST_DIR)/repos.conf/",) \
		"$(PORTAGE_DST)/repos.conf/"
	@echo "==> 3. Pointing make.profile -> $(PROFILE_REL)"
	@sudo ln -sfn "$(PROFILE_REL)" "$(PORTAGE_DST)/make.profile"
	@echo "==> 4. Syncing thin /etc/portage host overrides (HOST=$(HOST))"
	@sudo rsync -rpci --chown=root:root --chmod=F644 "$(HOST_DIR)/make.conf" "$(PORTAGE_DST)/make.conf"
	@for f in sets.conf smart-live-rebuild.conf; do \
		if [ -f "$(HOST_DIR)/$$f" ]; then \
			sudo rsync -rpci --chown=root:root --chmod=F644 "$(HOST_DIR)/$$f" "$(PORTAGE_DST)/$$f"; \
		fi; \
	done
	@for d in package.accept_keywords package.use package.mask package.env env; do \
		if [ -d "$(HOST_DIR)/$$d" ]; then \
			sudo mkdir -p "$(PORTAGE_DST)/$$d"; \
			sudo rsync -rpci --delete $(EXCLUDES) --chown=root:root --chmod=D755,F644 \
				"$(HOST_DIR)/$$d/" "$(PORTAGE_DST)/$$d/"; \
		fi; \
	done
	@echo "Applied HOST=$(HOST). Run 'make check' to verify."

pull: check-host
	@for f in package.use/zz-autounmask package.accept_keywords/zz-autounmask; do \
		if [ -f "$(PORTAGE_DST)/$$f" ]; then cp "$(PORTAGE_DST)/$$f" "$(HOST_DIR)/$$f"; fi; \
	done
	@git status -s

crossdev-dry: check-host
	@if [ ! -f "$(HOST_DIR)/crossdev.targets" ]; then \
		echo "No crossdev targets declared for HOST=$(HOST)."; \
		exit 0; \
	fi; \
	grep -vE '^[[:space:]]*(#|$$)' "$(HOST_DIR)/crossdev.targets" | while read -r args; do \
		echo "=== crossdev $$args ==="; \
		crossdev --show-target-cfg $$args; \
	done

crossdev: check-host
	@if [ ! -f "$(HOST_DIR)/crossdev.targets" ]; then \
		echo "No crossdev targets declared for HOST=$(HOST)."; \
		exit 0; \
	fi; \
	grep -vE '^[[:space:]]*(#|$$)' "$(HOST_DIR)/crossdev.targets" | while read -r args; do \
		echo "==> sudo crossdev $$args"; \
		sudo crossdev $$args; \
	done

check:
	emerge -pvuDN --ask=n --with-bdeps=y @world
	eix-test-obsolete
