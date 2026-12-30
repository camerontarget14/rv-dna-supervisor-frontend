VERSION := $(shell sed -n 's/^version: *//p' PACKAGE)
PKG := dist/dna_supervisor-$(VERSION).rvpkg
SOURCES := PACKAGE LICENSE dna_sup_mode.py dna_sup_auth.py dna_sup_api.py \
	dna_sup_sg.py dna_sup_version_id.py dna_sup_http.py dna_sup_recording.py \
	dna_sup_audio.py dna_sup_recorder.py dna_sup_transcript.py dna_sup_panel.py \
	dna_sup_notes.py dna_sup_background.py dna_sup_annotations.py \
	dna_sup_publish.py dna_sup_clips.py \
	version_id_paths.json

RV_APP ?= /Applications/RV.app
RVPKG ?= $(RV_APP)/Contents/MacOS/rvpkg
PYTHON ?= $(RV_APP)/Contents/MacOS/python3
RV_SUPPORT_AREA ?= $(HOME)/Library/Application Support/RV

.PHONY: package install uninstall test clean

package: $(PKG)

$(PKG): $(SOURCES)
	@mkdir -p dist
	rm -f $@
	zip -j $@ $(SOURCES)

install: package
	-"$(RVPKG)" -force -uninstall "$(RV_SUPPORT_AREA)/Packages/$(notdir $(PKG))"
	-"$(RVPKG)" -force -remove "$(RV_SUPPORT_AREA)/Packages/$(notdir $(PKG))"
	"$(RVPKG)" -force -install -add "$(RV_SUPPORT_AREA)" $(PKG)

uninstall:
	"$(RVPKG)" -force -uninstall "$(RV_SUPPORT_AREA)/Packages/$(notdir $(PKG))"
	"$(RVPKG)" -force -remove "$(RV_SUPPORT_AREA)/Packages/$(notdir $(PKG))"

test:
	"$(PYTHON)" -m unittest discover -s tests -v

clean:
	rm -rf dist
