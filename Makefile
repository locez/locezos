HOST        ?= $(shell hostname)
HOST_DIR    := hosts/$(HOST)
COMMON_DIR  := hosts/common
REPO_DST    := /var/db/repos/gentoo-config
PORTAGE_DST := /etc/portage
PROFILE_REL := ../../var/db/repos/gentoo-config/profiles/hosts/$(HOST)

EXCLUDES    := --exclude='cross-*' --exclude='clang.conf'

.PHONY: help check-host diff apply-dry backup apply pull check crossdev-dry crossdev \
	diff-etc apply-etc-dry apply-etc check-services apply-services \
	check-eselect apply-eselect

help:
	@echo "Detected HOST=$(HOST) (override with HOST=gentoo or HOST=mortis)"
	@echo ""
	@echo "Portage targets:"
	@echo "  make apply-dry       Preview sync to $(REPO_DST) and $(PORTAGE_DST) (no sudo)"
	@echo "  make diff            Show unified diff against $(PORTAGE_DST) (no sudo)"
	@echo "  make backup          Archive $(PORTAGE_DST) and /var/lib/portage/world to /root/"
	@echo "  make apply           Sync profile repo, switch make.profile, and sync $(PORTAGE_DST)"
	@echo "  make pull            Pull zz-autounmask changes from $(PORTAGE_DST) back into $(HOST_DIR)"
	@echo "  make crossdev-dry    Preview declared crossdev toolchains for HOST=$(HOST) (no sudo)"
	@echo "  make crossdev        Provision/update declared crossdev toolchains for HOST=$(HOST)"
	@echo "  make check           Run emerge pretend world & eix-test-obsolete"
	@echo ""
	@echo "System /etc, services & eselect targets:"
	@echo "  make diff-etc        Show unified diff of managed /etc files (no sudo)"
	@echo "  make apply-etc-dry   Preview managed /etc file updates (no sudo, never deletes)"
	@echo "  make apply-etc       Install managed /etc files as root:root 0644 (never deletes)"
	@echo "  make check-services  Check declared system/user units (supports -unit to disable)"
	@echo "  make apply-services  Enable missing units and disable '-unit' entries"
	@echo "  make check-eselect   Check declared eselect defaults for HOST=$(HOST) (no sudo)"
	@echo "  make apply-eselect   Apply declared eselect defaults for HOST=$(HOST)"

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

diff-etc: check-host
	@for base in "$(COMMON_DIR)/etc" "$(HOST_DIR)/etc"; do \
		[ -d "$$base" ] || continue; \
		(cd "$$base" && find . -type f | sort) | while read -r rel; do \
			rel="$${rel#./}"; \
			if [ "$$base" = "$(COMMON_DIR)/etc" ] && [ -f "$(HOST_DIR)/etc/$$rel" ]; then continue; fi; \
			if [ -f "/etc/$$rel" ]; then \
				diff -u "/etc/$$rel" "$$base/$$rel" || true; \
			else \
				diff -u --label "/etc/$$rel (missing)" /dev/null "$$base/$$rel" || true; \
			fi; \
		done; \
	done

apply-etc-dry: check-host
	@for base in "$(COMMON_DIR)/etc" "$(HOST_DIR)/etc"; do \
		[ -d "$$base" ] || continue; \
		(cd "$$base" && find . -type f | sort) | while read -r rel; do \
			rel="$${rel#./}"; \
			if [ "$$base" = "$(COMMON_DIR)/etc" ] && [ -f "$(HOST_DIR)/etc/$$rel" ]; then continue; fi; \
			want_mode=644; [ -x "$$base/$$rel" ] && want_mode=755; \
			if [ ! -f "/etc/$$rel" ]; then \
				echo "[NEW]    /etc/$$rel ($$want_mode)  <- $$base/$$rel"; \
			elif ! cmp -s "$$base/$$rel" "/etc/$$rel" || [ "$$(stat -c '%a' "/etc/$$rel")" != "$$want_mode" ]; then \
				echo "[UPDATE] /etc/$$rel ($$want_mode)  <- $$base/$$rel"; \
			fi; \
		done; \
	done

apply-etc: check-host
	@for base in "$(COMMON_DIR)/etc" "$(HOST_DIR)/etc"; do \
		[ -d "$$base" ] || continue; \
		(cd "$$base" && find . -type f | sort) | while read -r rel; do \
			rel="$${rel#./}"; \
			if [ "$$base" = "$(COMMON_DIR)/etc" ] && [ -f "$(HOST_DIR)/etc/$$rel" ]; then continue; fi; \
			want_mode=644; [ -x "$$base/$$rel" ] && want_mode=755; \
			if [ ! -f "/etc/$$rel" ] || ! cmp -s "$$base/$$rel" "/etc/$$rel" || [ "$$(stat -c '%a' "/etc/$$rel")" != "$$want_mode" ]; then \
				echo "Installing /etc/$$rel ($$want_mode)"; \
				sudo install -D -m "$$want_mode" -o root -g root "$$base/$$rel" "/etc/$$rel"; \
			fi; \
		done; \
	done
	@echo "Applied managed /etc files for HOST=$(HOST) (reload systemd/sysctl/udev as needed)."

check-services: check-host
	@for pair in "services:systemctl" "user-services:systemctl --user"; do \
		file="$(HOST_DIR)/$${pair%%:*}"; \
		cmd="$${pair#*:}"; \
		[ -f "$$file" ] || continue; \
		echo "=== $${pair%%:*} (HOST=$(HOST)) ==="; \
		grep -vE '^[[:space:]]*(#|$$)' "$$file" | while read -r entry; do \
			case "$$entry" in \
				-*) \
					unit="$${entry#-}"; \
					state=$$($$cmd is-enabled "$$unit" 2>/dev/null || true); \
					if [ "$$state" = "enabled" ] || [ "$$state" = "enabled-runtime" ]; then \
						printf "[DISABLE] %-38s (%s)\n" "$$unit" "$$state"; \
					else \
						printf "[OK]      %-38s (%s)\n" "$$unit" "$${state:-disabled}"; \
					fi ;; \
				*) \
					state=$$($$cmd is-enabled "$$entry" 2>/dev/null || true); \
					if [ "$$state" = "enabled" ] || [ "$$state" = "enabled-runtime" ] || [ "$$state" = "static" ]; then \
						printf "[OK]      %-38s (%s)\n" "$$entry" "$$state"; \
					else \
						printf "[ENABLE]  %-38s (%s)\n" "$$entry" "$${state:-not-found}"; \
					fi ;; \
			esac; \
		done; \
	done

apply-services: check-host
	@if [ -f "$(HOST_DIR)/services" ]; then \
		grep -vE '^[[:space:]]*(#|$$)' "$(HOST_DIR)/services" | while read -r entry; do \
			case "$$entry" in \
				-*) \
					unit="$${entry#-}"; \
					state=$$(systemctl is-enabled "$$unit" 2>/dev/null || true); \
					if [ "$$state" = "enabled" ] || [ "$$state" = "enabled-runtime" ]; then \
						echo "==> sudo systemctl disable --now $$unit"; \
						sudo systemctl disable --now "$$unit"; \
					fi ;; \
				*) \
					state=$$(systemctl is-enabled "$$entry" 2>/dev/null || true); \
					if [ "$$state" != "enabled" ] && [ "$$state" != "static" ]; then \
						echo "==> sudo systemctl enable $$entry"; \
						sudo systemctl enable "$$entry"; \
					fi ;; \
			esac; \
		done; \
	fi
	@if [ -f "$(HOST_DIR)/user-services" ]; then \
		grep -vE '^[[:space:]]*(#|$$)' "$(HOST_DIR)/user-services" | while read -r entry; do \
			case "$$entry" in \
				-*) \
					unit="$${entry#-}"; \
					state=$$(systemctl --user is-enabled "$$unit" 2>/dev/null || true); \
					if [ "$$state" = "enabled" ] || [ "$$state" = "enabled-runtime" ]; then \
						echo "==> systemctl --user disable --now $$unit"; \
						systemctl --user disable --now "$$unit"; \
					fi ;; \
				*) \
					state=$$(systemctl --user is-enabled "$$entry" 2>/dev/null || true); \
					if [ "$$state" != "enabled" ] && [ "$$state" != "static" ]; then \
						echo "==> systemctl --user enable --now $$entry"; \
						systemctl --user enable --now "$$entry"; \
					fi ;; \
			esac; \
		done; \
	fi

check-eselect: check-host
	@if [ ! -f "$(HOST_DIR)/eselect" ]; then \
		echo "No eselect defaults declared for HOST=$(HOST)."; \
		exit 0; \
	fi; \
	grep -vE '^[[:space:]]*(#|$$)' "$(HOST_DIR)/eselect" | while read -r mod target; do \
		cur=$$(eselect --brief "$$mod" show 2>/dev/null | tr -d '[:space:]' || true); \
		if [ "$$cur" = "$$target" ]; then \
			printf "[OK]   %-15s %s\n" "$$mod" "$$cur"; \
		else \
			printf "[SET]  %-15s %s -> %s\n" "$$mod" "$${cur:-unset}" "$$target"; \
		fi; \
	done

apply-eselect: check-host
	@if [ ! -f "$(HOST_DIR)/eselect" ]; then \
		echo "No eselect defaults declared for HOST=$(HOST)."; \
		exit 0; \
	fi; \
	grep -vE '^[[:space:]]*(#|$$)' "$(HOST_DIR)/eselect" | while read -r mod target; do \
		cur=$$(eselect --brief "$$mod" show 2>/dev/null | tr -d '[:space:]' || true); \
		if [ "$$cur" != "$$target" ]; then \
			echo "==> sudo eselect $$mod set $$target"; \
			sudo eselect "$$mod" set "$$target"; \
		fi; \
	done

check:
	emerge -pvuDN --ask=n --with-bdeps=y @world
	eix-test-obsolete
