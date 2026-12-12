# Two ways to install:
#
#   make install-user   symlinks into ~/.local and the systemd user directory,
#                       so edits in this checkout take effect immediately
#   make install        copies into $(DESTDIR)$(PREFIX) for packaging
#
# Both also install the Plasma widget (plasma/), which shows the level next to
# the symbol on the panel; add it with "Add Widgets…" and look for Luxtide.
#
# Both install a login entry (XDG autostart), so the daemon starts at the next
# login on any desktop, with or without systemd. To start it right away:
#
#   luxtide autostart
#
# Turn starting at login on or off in the tray menu, the settings window or
# with `luxtide autostart --on|--off`.
#
# Translations: po/LANG.po for the program, po/plasma/LANG.po for the widget.
# `make pot` extracts the texts again and `make update-po` merges them into
# every language; `make mo` compiles them into build/locale, where a program
# run from this checkout finds them.

PREFIX ?= /usr
SYSCONFDIR ?= /etc
DESTDIR ?=
LIBDIR = $(PREFIX)/lib/luxtide
BINS = luxtide dim luxtide-settings
DESKTOP = io.github.MikolajQ.Luxtide.Settings.desktop
AUTOSTART = io.github.MikolajQ.Luxtide.desktop
PLASMOID = io.github.MikolajQ.Luxtide
HERE := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
USER_BIN = $(HOME)/.local/bin
USER_UNITS = $(HOME)/.config/systemd/user
USER_APPS = $(HOME)/.local/share/applications
USER_AUTOSTART = $(or $(XDG_CONFIG_HOME),$(HOME)/.config)/autostart
USER_PLASMOIDS = $(or $(XDG_DATA_HOME),$(HOME)/.local/share)/plasma/plasmoids
BUILD = $(HERE)/build
UNIT = luxtide.service
# The project's former name, cleaned up by install-user.
LEGACY = ddc-sun-dimmer
LEGACY_AUTOSTART = $(USER_AUTOSTART)/io.github.DdcSunDimmer.desktop
LANGS = $(basename $(notdir $(wildcard po/*.po)))
APPLET_DOMAIN = plasma_applet_$(PLASMOID)
USER_LOCALE = $(or $(XDG_DATA_HOME),$(HOME)/.local/share)/locale
MO = $(foreach lang,$(LANGS),$(BUILD)/locale/$(lang)/LC_MESSAGES/luxtide.mo \
	$(BUILD)/locale/$(lang)/LC_MESSAGES/$(APPLET_DOMAIN).mo)

.PHONY: test test-shell test-keyboard install install-user uninstall-user remove-legacy-user \
	mo pot update-po

test:
	python3 -m unittest discover -s tests

# The daemon against a stand-in for GNOME Shell's brightness, on a private bus.
test-shell:
	dbus-run-session -- python3 tools/shell-test/run.py $(HERE)

test-keyboard:
	dbus-run-session -- python3 tools/keyboard-test/run.py $(HERE) gnome
	dbus-run-session -- python3 tools/keyboard-test/run.py $(HERE) kde

# Named like what they become: systemd warns about a unit linked under a
# different name.
mo: $(MO)

$(BUILD)/locale/%/LC_MESSAGES/luxtide.mo: po/%.po
	mkdir -p $(dir $@)
	msgfmt --check -o $@ $<

$(BUILD)/locale/%/LC_MESSAGES/$(APPLET_DOMAIN).mo: po/plasma/%.po
	mkdir -p $(dir $@)
	msgfmt --check -o $@ $<

pot:
	xgettext --from-code=UTF-8 --language=Python --add-comments=Translators \
		--keyword=_ --keyword=N_ --keyword=ngettext:1,2 --keyword=pgettext:1c,2 \
		--package-name=luxtide --msgid-bugs-address=https://github.com/MikolajQ/luxtide/issues \
		--sort-by-file -o po/luxtide.pot $$(find luxtide -name '*.py' | sort)
	xgettext --from-code=UTF-8 --language=JavaScript --add-comments=Translators \
		--keyword=i18n:1 --keyword=i18nc:1c,2 --keyword=i18np:1,2 --keyword=i18ncp:1c,2,3 \
		--package-name=$(APPLET_DOMAIN) \
		--msgid-bugs-address=https://github.com/MikolajQ/luxtide/issues \
		--sort-by-file -o po/plasma/$(APPLET_DOMAIN).pot plasma/contents/ui/main.qml

update-po: pot
	for lang in $(LANGS); do \
		msgmerge --quiet --update --backup=none po/$$lang.po po/luxtide.pot; \
		msgmerge --quiet --update --backup=none po/plasma/$$lang.po \
			po/plasma/$(APPLET_DOMAIN).pot; \
	done

$(BUILD)/%: systemd/%
	mkdir -p $(BUILD)
	sed 's|@BINDIR@|$(USER_BIN)|' $< > $@

$(BUILD)/%: data/%
	mkdir -p $(BUILD)
	sed 's|@BINDIR@|$(USER_BIN)|' $< > $@

# The login entry is a plain file, not a link into the checkout, because
# turning autostart off rewrites it. An existing one, perhaps turned off, is
# left alone.
install-user: remove-legacy-user $(BUILD)/$(UNIT) $(BUILD)/$(DESKTOP) mo
	mkdir -p $(USER_BIN) $(USER_UNITS) $(USER_APPS) $(USER_AUTOSTART)
	for bin in $(BINS); do ln -sfn $(HERE)/bin/$$bin $(USER_BIN)/$$bin; done
	ln -sfn $(BUILD)/$(UNIT) $(USER_UNITS)/$(UNIT)
	ln -sfn $(BUILD)/$(DESKTOP) $(USER_APPS)/$(DESKTOP)
	mkdir -p $(USER_PLASMOIDS)
	ln -sfn $(HERE)/plasma $(USER_PLASMOIDS)/$(PLASMOID)
	for lang in $(LANGS); do \
		mkdir -p $(USER_LOCALE)/$$lang/LC_MESSAGES; \
		ln -sfn $(BUILD)/locale/$$lang/LC_MESSAGES/$(APPLET_DOMAIN).mo \
			$(USER_LOCALE)/$$lang/LC_MESSAGES/$(APPLET_DOMAIN).mo; \
	done
	test -e $(USER_AUTOSTART)/$(AUTOSTART) || \
		sed 's|@BINDIR@|$(USER_BIN)|' data/$(AUTOSTART) > $(USER_AUTOSTART)/$(AUTOSTART)
	-command -v systemctl >/dev/null && systemctl --user daemon-reload

uninstall-user:
	-command -v systemctl >/dev/null && systemctl --user disable --now $(UNIT)
	for bin in $(BINS); do rm -f $(USER_BIN)/$$bin; done
	rm -f $(USER_UNITS)/$(UNIT) $(USER_APPS)/$(DESKTOP) $(USER_AUTOSTART)/$(AUTOSTART)
	rm -f $(USER_PLASMOIDS)/$(PLASMOID)
	for lang in $(LANGS); do rm -f $(USER_LOCALE)/$$lang/LC_MESSAGES/$(APPLET_DOMAIN).mo; done

# Leftovers of a ddc-sun-dimmer install-user; does nothing when there are
# none. A login entry that was turned off stays off under the new name.
remove-legacy-user:
	-command -v systemctl >/dev/null && systemctl --user stop $(LEGACY).service 2>/dev/null
	rm -f $(USER_BIN)/$(LEGACY) $(USER_BIN)/$(LEGACY)-gui $(USER_UNITS)/$(LEGACY).service \
		$(USER_UNITS)/*.wants/$(LEGACY).service \
		$(USER_APPS)/io.github.DdcSunDimmer.Settings.desktop
	if [ -e $(LEGACY_AUTOSTART) ]; then \
		if [ ! -e $(USER_AUTOSTART)/$(AUTOSTART) ] && grep -qE \
		    '^(Hidden=true|X-GNOME-Autostart-enabled=false)' $(LEGACY_AUTOSTART); then \
			{ sed 's|@BINDIR@|$(USER_BIN)|; s|=true$$|=false|' data/$(AUTOSTART); \
			  echo Hidden=true; } > $(USER_AUTOSTART)/$(AUTOSTART); \
		fi; \
		rm -f $(LEGACY_AUTOSTART); \
	fi

install: mo
	install -d $(DESTDIR)$(LIBDIR)/bin $(DESTDIR)$(PREFIX)/bin
	cp -r luxtide $(DESTDIR)$(LIBDIR)/
	find $(DESTDIR)$(LIBDIR) -name __pycache__ -prune -exec rm -rf {} +
	for bin in $(BINS); do \
		install -m755 bin/$$bin $(DESTDIR)$(LIBDIR)/bin/$$bin; \
		ln -sfn $(LIBDIR)/bin/$$bin $(DESTDIR)$(PREFIX)/bin/$$bin; \
	done
	install -d $(DESTDIR)$(PREFIX)/lib/systemd/user $(DESTDIR)$(PREFIX)/share/applications
	sed 's|@BINDIR@|$(PREFIX)/bin|' systemd/$(UNIT) \
		> $(DESTDIR)$(PREFIX)/lib/systemd/user/$(UNIT)
	sed 's|@BINDIR@|$(PREFIX)/bin|' data/$(DESKTOP) \
		> $(DESTDIR)$(PREFIX)/share/applications/$(DESKTOP)
	install -d $(DESTDIR)$(SYSCONFDIR)/xdg/autostart
	sed 's|@BINDIR@|$(PREFIX)/bin|' data/$(AUTOSTART) \
		> $(DESTDIR)$(SYSCONFDIR)/xdg/autostart/$(AUTOSTART)
	install -Dm644 plasma/metadata.json \
		$(DESTDIR)$(PREFIX)/share/plasma/plasmoids/$(PLASMOID)/metadata.json
	install -Dm644 plasma/contents/ui/main.qml \
		$(DESTDIR)$(PREFIX)/share/plasma/plasmoids/$(PLASMOID)/contents/ui/main.qml
	for lang in $(LANGS); do \
		for domain in luxtide $(APPLET_DOMAIN); do \
			install -Dm644 $(BUILD)/locale/$$lang/LC_MESSAGES/$$domain.mo \
				$(DESTDIR)$(PREFIX)/share/locale/$$lang/LC_MESSAGES/$$domain.mo; \
		done; \
	done
	install -Dm644 config/config.example $(DESTDIR)$(PREFIX)/share/doc/luxtide/config.example
	install -Dm644 LICENSE $(DESTDIR)$(PREFIX)/share/licenses/luxtide/LICENSE
