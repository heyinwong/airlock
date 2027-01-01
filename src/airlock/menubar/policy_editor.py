"""Native macOS Policy Editor: Natural Language -> Rules, Block/Allow, File/PDF Import & Cyberbullying Shield."""

from __future__ import annotations

import threading
from typing import Any

import AppKit
import objc
from Foundation import NSMakeRect

from airlock.privacy.custom_policy import (
    CompiledPolicyPatch,
    compile_natural_language_policy,
    extract_personal_terms_from_document,
    extract_terms_from_wordlist_file,
)
from airlock.ui_tokens import sf_symbol


def _label(text: str, frame, *, size: float = 12.0, bold: bool = False, muted: bool = False, mono: bool = False):
    lbl = AppKit.NSTextField.alloc().initWithFrame_(frame)
    lbl.setStringValue_(text)
    lbl.setBezeled_(False)
    lbl.setDrawsBackground_(False)
    lbl.setEditable_(False)
    lbl.setSelectable_(False)
    w = AppKit.NSFontWeightMedium if bold else AppKit.NSFontWeightRegular
    font = (
        AppKit.NSFont.monospacedSystemFontOfSize_weight_(size, w)
        if mono
        else AppKit.NSFont.systemFontOfSize_weight_(size, w)
    )
    lbl.setFont_(font)
    lbl.setTextColor_(
        AppKit.NSColor.secondaryLabelColor() if muted else AppKit.NSColor.labelColor()
    )
    return lbl


def _btn(title: str, frame, target: Any, action: str, symbol: str | None = None) -> AppKit.NSButton:
    b = AppKit.NSButton.alloc().initWithFrame_(frame)
    b.setTitle_(title)
    b.setBezelStyle_(AppKit.NSBezelStyleRounded)
    if symbol:
        img = sf_symbol(symbol, title, point_size=12.0)
        if img is not None:
            b.setImage_(img)
            b.setImagePosition_(AppKit.NSImageLeading)
    b.setTarget_(target)
    b.setAction_(action)
    return b


class _PolicyEditorTarget(AppKit.NSObject):
    def initWithEditor_(self, editor):
        self = objc.super(_PolicyEditorTarget, self).init()
        if self is None:
            return None
        self._ed = editor
        return self

    def onPreviewNL_(self, _sender):
        self._ed.preview_natural_language()

    def onApplyNL_(self, _sender):
        self._ed.apply_natural_language()

    def onAddTerm_(self, _sender):
        self._ed.add_manual_term()

    def onRemoveTerm_(self, _sender):
        self._ed.remove_manual_term()

    def onClearAllTerms_(self, _sender):
        self._ed.clear_all_terms()

    def onImportWordlist_(self, _sender):
        self._ed.import_wordlist_dialog()

    def onScanPersonalDoc_(self, _sender):
        self._ed.scan_personal_doc_dialog()

    def onToggleToxicity_(self, sender):
        enabled = bool(sender.state() == AppKit.NSControlStateValueOn)
        self._ed.set_toxicity(enabled)

    def onToxicitySensitivity_(self, sender):
        idx = int(sender.selectedSegment())
        thresholds = (0.58, 0.72, 0.85)
        if 0 <= idx < len(thresholds):
            self._ed.set_toxicity_threshold(thresholds[idx])

    def onPresetCyberbullying_(self, _sender):
        self._ed.apply_preset_cyberbullying()

    def onPresetCombo_(self, _sender):
        self._ed.apply_preset_combo()

    def onPresetReset_(self, _sender):
        self._ed.apply_preset_reset()


class AirlockPolicyEditor:
    """Native macOS custom rules & content-shield window (no special hardware required)."""

    def __init__(self, app_delegate: Any) -> None:
        self.app_delegate = app_delegate
        self._target = _PolicyEditorTarget.alloc().initWithEditor_(self)
        self._pending_patch: CompiledPolicyPatch | None = None

        w, h = 520.0, 448.0
        screen = AppKit.NSScreen.mainScreen() or AppKit.NSScreen.screens()[0]
        sf = screen.visibleFrame()
        x = float(sf.origin.x + (sf.size.width - w) * 0.5)
        y = float(sf.origin.y + (sf.size.height - h) * 0.55)

        self.window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(x, y, w, h),
            AppKit.NSWindowStyleMaskTitled
            | AppKit.NSWindowStyleMaskClosable
            | AppKit.NSWindowStyleMaskMiniaturizable,
            AppKit.NSBackingStoreBuffered,
            False,
        )
        self.window.setTitle_("Airlock — Custom Rules & Content Shield")
        self.window.setReleasedWhenClosed_(False)

        vfx = AppKit.NSVisualEffectView.alloc().initWithFrame_(NSMakeRect(0, 0, w, h))
        vfx.setMaterial_(AppKit.NSVisualEffectMaterialSidebar)
        vfx.setBlendingMode_(AppKit.NSVisualEffectBlendingModeBehindWindow)
        vfx.setState_(AppKit.NSVisualEffectStateFollowsWindowActiveState)
        self.window.setContentView_(vfx)

        tabs = AppKit.NSTabView.alloc().initWithFrame_(NSMakeRect(12, 12, w - 24, h - 24))
        tabs.addTabViewItem_(self._build_tab_tell_ai(w - 44, h - 76))
        tabs.addTabViewItem_(self._build_tab_lists_and_files(w - 44, h - 76))
        tabs.addTabViewItem_(self._build_tab_content_shield(w - 44, h - 76))
        vfx.addSubview_(tabs)

        self.refresh()

    # ---- Tab 1: Tell AI (Natural Language -> Policy) ----
    def _build_tab_tell_ai(self, w: float, h: float) -> AppKit.NSTabViewItem:
        item = AppKit.NSTabViewItem.alloc().initWithIdentifier_("tell_ai")
        item.setLabel_("Tell AI")
        view = AppKit.NSView.alloc().initWithFrame_(NSMakeRect(0, 0, w, h))

        view.addSubview_(
            _label(
                "Describe what to hide or keep visible (English or Chinese):",
                NSMakeRect(10, h - 28, w - 20, 18),
                size=12.0,
                bold=True,
            )
        )
        view.addSubview_(
            _label(
                'Example: "Hide Dune 3 spoilers, PROJ- IDs, and cyberbullying; never hide test@example.com"',
                NSMakeRect(10, h - 46, w - 20, 16),
                size=10.5,
                muted=True,
            )
        )

        scroll = AppKit.NSScrollView.alloc().initWithFrame_(NSMakeRect(10, h - 132, w - 20, 80))
        scroll.setHasVerticalScroller_(True)
        scroll.setBorderType_(AppKit.NSBezelBorder)
        self._nl_input = AppKit.NSTextView.alloc().initWithFrame_(NSMakeRect(0, 0, w - 20, 80))
        self._nl_input.setFont_(AppKit.NSFont.systemFontOfSize_(12.5))
        self._nl_input.setRichText_(False)
        scroll.setDocumentView_(self._nl_input)
        view.addSubview_(scroll)

        # Optional universal OpenAI-compatible endpoint (blank = built-in zero-setup offline compiler)
        view.addSubview_(
            _label(
                "Optional OpenAI-compatible endpoint (leave blank for built-in offline compiler):",
                NSMakeRect(10, h - 158, w - 20, 16),
                size=10.5,
                muted=True,
            )
        )
        self._ep_field = AppKit.NSTextField.alloc().initWithFrame_(NSMakeRect(10, h - 184, w - 166, 22))
        self._ep_field.setPlaceholderString_("http://localhost:11434/v1  (optional Ollama / API)")
        view.addSubview_(self._ep_field)

        self._model_field = AppKit.NSTextField.alloc().initWithFrame_(NSMakeRect(w - 148, h - 184, 138, 22))
        self._model_field.setPlaceholderString_("model (e.g. qwen3:8b)")
        view.addSubview_(self._model_field)

        view.addSubview_(
            _btn("Preview Rules", NSMakeRect(10, h - 220, 150, 28), self._target, "onPreviewNL:", "wand.and.stars")
        )
        self._apply_nl_btn = _btn(
            "Apply to Airlock", NSMakeRect(168, h - 220, 156, 28), self._target, "onApplyNL:", "checkmark.circle"
        )
        view.addSubview_(self._apply_nl_btn)

        # Compiled Preview Box
        p_scroll = AppKit.NSScrollView.alloc().initWithFrame_(NSMakeRect(10, 10, w - 20, h - 240))
        p_scroll.setHasVerticalScroller_(True)
        p_scroll.setBorderType_(AppKit.NSBezelBorder)
        self._nl_preview = AppKit.NSTextView.alloc().initWithFrame_(NSMakeRect(0, 0, w - 20, h - 240))
        self._nl_preview.setEditable_(False)
        self._nl_preview.setFont_(AppKit.NSFont.monospacedSystemFontOfSize_weight_(11.0, AppKit.NSFontWeightRegular))
        p_scroll.setDocumentView_(self._nl_preview)
        view.addSubview_(p_scroll)

        item.setView_(view)
        return item

    # ---- Tab 2: Block / Allow Lists & File/PDF Upload ----
    def _build_tab_lists_and_files(self, w: float, h: float) -> AppKit.NSTabViewItem:
        item = AppKit.NSTabViewItem.alloc().initWithIdentifier_("lists")
        item.setLabel_("Block / Allow & Files")
        view = AppKit.NSView.alloc().initWithFrame_(NSMakeRect(0, 0, w, h))

        self._term_field = AppKit.NSTextField.alloc().initWithFrame_(NSMakeRect(10, h - 34, w - 200, 24))
        self._term_field.setPlaceholderString_("Enter word, name, project codename, or email…")
        view.addSubview_(self._term_field)

        self._list_mode_seg = AppKit.NSSegmentedControl.alloc().initWithFrame_(NSMakeRect(w - 184, h - 34, 174, 24))
        self._list_mode_seg.setSegmentCount_(2)
        self._list_mode_seg.setLabel_forSegment_("Must Hide", 0)
        self._list_mode_seg.setLabel_forSegment_("Never Hide", 1)
        self._list_mode_seg.setWidth_forSegment_(85.0, 0)
        self._list_mode_seg.setWidth_forSegment_(85.0, 1)
        self._list_mode_seg.setSelectedSegment_(0)
        view.addSubview_(self._list_mode_seg)

        view.addSubview_(_btn("Add", NSMakeRect(10, h - 68, 76, 26), self._target, "onAddTerm:", "plus"))
        view.addSubview_(_btn("Remove", NSMakeRect(92, h - 68, 92, 26), self._target, "onRemoveTerm:", "minus"))
        view.addSubview_(
            _btn("Clear All", NSMakeRect(w - 98, h - 68, 88, 26), self._target, "onClearAllTerms:", "trash")
        )

        # File & Resume Upload Buttons
        half = (w - 28) * 0.5
        view.addSubview_(
            _btn(
                "Import Word List (.txt / .csv)…",
                NSMakeRect(10, h - 104, half, 28),
                self._target,
                "onImportWordlist:",
                "doc.badge.plus",
            )
        )
        view.addSubview_(
            _btn(
                "Scan Personal File / PDF…",
                NSMakeRect(18 + half, h - 104, half, 28),
                self._target,
                "onScanPersonalDoc:",
                "person.text.rectangle",
            )
        )

        self._file_status_lbl = _label("", NSMakeRect(10, h - 126, w - 20, 16), size=10.5, muted=True)
        view.addSubview_(self._file_status_lbl)

        # Active Custom Rules Overview
        l_scroll = AppKit.NSScrollView.alloc().initWithFrame_(NSMakeRect(10, 10, w - 20, h - 144))
        l_scroll.setHasVerticalScroller_(True)
        l_scroll.setBorderType_(AppKit.NSBezelBorder)
        self._lists_view = AppKit.NSTextView.alloc().initWithFrame_(NSMakeRect(0, 0, w - 20, h - 144))
        self._lists_view.setEditable_(False)
        self._lists_view.setFont_(AppKit.NSFont.monospacedSystemFontOfSize_weight_(11.0, AppKit.NSFontWeightRegular))
        l_scroll.setDocumentView_(self._lists_view)
        view.addSubview_(l_scroll)

        item.setView_(view)
        return item

    # ---- Tab 3: Cyberbullying & Content Shield ----
    def _build_tab_content_shield(self, w: float, h: float) -> AppKit.NSTabViewItem:
        item = AppKit.NSTabViewItem.alloc().initWithIdentifier_("content")
        item.setLabel_("Cyberbullying Shield")
        view = AppKit.NSView.alloc().initWithFrame_(NSMakeRect(0, 0, w, h))

        self._tox_chk = AppKit.NSButton.alloc().initWithFrame_(NSMakeRect(10, h - 36, w - 20, 22))
        self._tox_chk.setButtonType_(AppKit.NSButtonTypeSwitch)
        self._tox_chk.setTitle_("Hide cyberbullying, threats, insults & hate speech (Local 22 MB ONNX)")
        self._tox_chk.setTarget_(self._target)
        self._tox_chk.setAction_("onToggleToxicity:")
        view.addSubview_(self._tox_chk)

        self._tox_status_lbl = _label("", NSMakeRect(30, h - 56, w - 40, 16), size=10.5, muted=True, mono=True)
        view.addSubview_(self._tox_status_lbl)

        view.addSubview_(_label("Detection Sensitivity", NSMakeRect(10, h - 90, 180, 16), size=11.5, bold=True))
        self._tox_sens_seg = AppKit.NSSegmentedControl.alloc().initWithFrame_(NSMakeRect(10, h - 120, w - 20, 26))
        self._tox_sens_seg.setSegmentCount_(3)
        sw = (w - 26) / 3.0
        for i, lbl in enumerate(("Strict (0.58)", "Balanced (0.72)", "High-Confidence (0.85)")):
            self._tox_sens_seg.setLabel_forSegment_(lbl, i)
            self._tox_sens_seg.setWidth_forSegment_(sw, i)
        self._tox_sens_seg.setTarget_(self._target)
        self._tox_sens_seg.setAction_("onToxicitySensitivity:")
        view.addSubview_(self._tox_sens_seg)

        view.addSubview_(_label("One-Click Scenario Presets", NSMakeRect(10, h - 160, 220, 16), size=11.5, bold=True))
        view.addSubview_(
            _btn(
                "Cyberbullying & Anti-Harassment Only (Discord / X / Social)",
                NSMakeRect(10, h - 194, w - 20, 30),
                self._target,
                "onPresetCyberbullying:",
                "hand.raised.fill",
            )
        )
        view.addSubview_(
            _btn(
                "Full Shield: Secrets + PII + Cyberbullying + Notifications",
                NSMakeRect(10, h - 230, w - 20, 30),
                self._target,
                "onPresetCombo:",
                "shield.lefthalf.filled",
            )
        )
        view.addSubview_(
            _btn(
                "Reset to Developer Screen-Share Defaults",
                NSMakeRect(10, h - 266, w - 20, 28),
                self._target,
                "onPresetReset:",
                "arrow.counterclockwise",
            )
        )

        item.setView_(view)
        return item

    # ---- Actions ----
    def show(self) -> None:
        self.refresh()
        self.window.makeKeyAndOrderFront_(None)
        AppKit.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)

    def refresh(self) -> None:
        priv = self.app_delegate._privacy
        pol = priv.custom_policy
        self._ep_field.setStringValue_(pol.nl_endpoint)
        self._model_field.setStringValue_(pol.nl_model)

        lines = [
            f"MUST HIDE ({len(pol.block_terms)}):",
            *(f"  - {b.term}  [{b.label}]" for b in pol.block_terms),
            "" if pol.block_terms else "  (none)",
            f"\nNEVER HIDE / ALLOWLIST ({len(pol.allow_terms)}):",
            *(f"  + {a.term}" for a in pol.allow_terms),
            "" if pol.allow_terms else "  (none)",
            f"\nCUSTOM REGEXES ({len(pol.custom_regexes)}):",
            *(f"  * {r.name}: {r.pattern}" for r in pol.custom_regexes),
            "" if pol.custom_regexes else "  (none)",
        ]
        self._lists_view.setString_("\n".join(lines))

        tox = priv.toxicity_detector
        self._tox_chk.setState_(
            AppKit.NSControlStateValueOn if tox.enabled else AppKit.NSControlStateValueOff
        )
        self._tox_status_lbl.setStringValue_(
            f"Model: {tox.backend_name} · status={tox.status} · threshold={tox.threshold:.2f} · 100% local"
        )
        idx = 0 if tox.threshold <= 0.62 else (1 if tox.threshold <= 0.78 else 2)
        self._tox_sens_seg.setSelectedSegment_(idx)

    def _rescan_all(self) -> None:
        for c in self.app_delegate.all_controllers():
            c.force_rescan()
        self.app_delegate._save_current_settings()
        if self.app_delegate._control_panel is not None:
            self.app_delegate._control_panel.refresh()
        self.refresh()

    def _format_patch_preview(self, patch: CompiledPolicyPatch) -> str:
        out = [f"Compiler: {patch.compiler_used}", f"Summary : {patch.summary}", ""]
        if patch.block_terms:
            out.append("Will ADD to Must Hide:")
            for b in patch.block_terms:
                out.append(f"  - {b.term}  [{b.label}]")
        if patch.allow_terms:
            out.append("Will ADD to Never Hide (Allowlist):")
            for a in patch.allow_terms:
                out.append(f"  + {a.term}")
        if patch.custom_regexes:
            out.append("Will ADD Custom Regex:")
            for r in patch.custom_regexes:
                out.append(f"  * {r.name}: {r.pattern}")
        if patch.enable_toxicity is not None:
            out.append(f"Cyberbullying Shield -> {'ON' if patch.enable_toxicity else 'OFF'}")
        if patch.enable_privacy_ai is not None:
            out.append(f"Local Privacy AI -> {'ON' if patch.enable_privacy_ai else 'OFF'}")
        if patch.hide_notifications is not None:
            out.append(f"Hide Notifications -> {'ON' if patch.hide_notifications else 'OFF'}")
        return "\n".join(out)

    def preview_natural_language(self) -> None:
        prompt = str(self._nl_input.string() or "").strip()
        ep = str(self._ep_field.stringValue() or "").strip()
        mdl = str(self._model_field.stringValue() or "").strip()
        pol = self.app_delegate._privacy.custom_policy
        pol.nl_endpoint = ep
        pol.nl_model = mdl
        pol.save()

        if not prompt:
            self._nl_preview.setString_("Type an instruction above first, then click Preview Rules.")
            return

        self._nl_preview.setString_("Compiling rules…")

        def _work():
            patch = compile_natural_language_policy(
                prompt, endpoint=ep, model=mdl, api_key=pol.nl_api_key
            )
            self._pending_patch = patch
            txt = self._format_patch_preview(patch)
            AppKit.NSOperationQueue.mainQueue().addOperationWithBlock_(
                lambda: self._nl_preview.setString_(txt)
            )

        threading.Thread(target=_work, daemon=True).start()

    def apply_natural_language(self) -> None:
        if self._pending_patch is None:
            prompt = str(self._nl_input.string() or "").strip()
            if not prompt:
                return
            pol = self.app_delegate._privacy.custom_policy
            self._pending_patch = compile_natural_language_policy(
                prompt,
                endpoint=str(self._ep_field.stringValue() or "").strip(),
                model=str(self._model_field.stringValue() or "").strip(),
                api_key=pol.nl_api_key,
            )

        patch = self._pending_patch
        pol = self.app_delegate._privacy.custom_policy
        added = pol.apply_patch(patch)
        if patch.enable_toxicity is not None:
            self.app_delegate._controller.set_toxicity_enabled(patch.enable_toxicity)
        if patch.enable_privacy_ai is not None:
            self.app_delegate.apply_nlp_all(patch.enable_privacy_ai)
        if patch.hide_notifications is not None:
            for c in self.app_delegate.all_controllers():
                c.hide_notifications = patch.hide_notifications
        self._pending_patch = None
        self._nl_preview.setString_(f"Applied cleanly ({added} new rules saved to ~/.airlock/custom_policy.json).")
        self._rescan_all()

    def add_manual_term(self) -> None:
        term = str(self._term_field.stringValue() or "").strip()
        if not term:
            return
        pol = self.app_delegate._privacy.custom_policy
        if int(self._list_mode_seg.selectedSegment()) == 0:
            pol.add_block_term(term)
            self._file_status_lbl.setStringValue_(f"Added to Must Hide: {term}")
        else:
            pol.add_allow_term(term)
            self._file_status_lbl.setStringValue_(f"Added to Never Hide (Allowlist): {term}")
        pol.save()
        self._term_field.setStringValue_("")
        self._rescan_all()

    def remove_manual_term(self) -> None:
        term = str(self._term_field.stringValue() or "").strip()
        if not term:
            return
        pol = self.app_delegate._privacy.custom_policy
        pol.remove_block_term(term)
        pol.remove_allow_term(term)
        pol.save()
        self._term_field.setStringValue_("")
        self._file_status_lbl.setStringValue_(f"Removed: {term}")
        self._rescan_all()

    def clear_all_terms(self) -> None:
        pol = self.app_delegate._privacy.custom_policy
        pol.block_terms.clear()
        pol.allow_terms.clear()
        pol.custom_regexes.clear()
        pol.recompile()
        pol.save()
        self._file_status_lbl.setStringValue_("Cleared all custom terms and regexes.")
        self._rescan_all()

    def import_wordlist_dialog(self) -> None:
        panel = AppKit.NSOpenPanel.openPanel()
        panel.setCanChooseFiles_(True)
        panel.setCanChooseDirectories_(False)
        panel.setAllowsMultipleSelection_(False)
        if panel.runModal() != AppKit.NSModalResponseOK:
            return
        url = panel.URL()
        if url is None:
            return
        path = str(url.path())
        try:
            terms = extract_terms_from_wordlist_file(path)
            pol = self.app_delegate._privacy.custom_policy
            is_block = int(self._list_mode_seg.selectedSegment()) == 0
            count = 0
            for t in terms:
                ok = pol.add_block_term(t) if is_block else pol.add_allow_term(t)
                if ok:
                    count += 1
            pol.save()
            target_lbl = "Must Hide" if is_block else "Never Hide"
            self._file_status_lbl.setStringValue_(f"Imported {count} terms into {target_lbl} from {url.lastPathComponent()}.")
            self._rescan_all()
        except Exception as exc:
            self._file_status_lbl.setStringValue_(f"Import failed: {exc}")

    def scan_personal_doc_dialog(self) -> None:
        panel = AppKit.NSOpenPanel.openPanel()
        panel.setCanChooseFiles_(True)
        panel.setCanChooseDirectories_(False)
        panel.setAllowsMultipleSelection_(False)
        if panel.runModal() != AppKit.NSModalResponseOK:
            return
        url = panel.URL()
        if url is None:
            return
        path = str(url.path())
        fname = str(url.lastPathComponent())
        self._file_status_lbl.setStringValue_(f"Scanning {fname} locally…")

        def _work():
            try:
                extracted = extract_personal_terms_from_document(path, self.app_delegate._privacy)
                pol = self.app_delegate._privacy.custom_policy
                added = 0
                for term, cat in extracted:
                    if pol.add_block_term(term, label=f"MY:{cat.upper()}", category=cat):
                        added += 1
                pol.save()
                msg = f"Extracted & added {added} personal items from {fname} to Must Hide."
            except Exception as exc:
                msg = f"Scan failed: {exc}"

            def _finish():
                self._file_status_lbl.setStringValue_(msg)
                self._rescan_all()

            AppKit.NSOperationQueue.mainQueue().addOperationWithBlock_(_finish)

        threading.Thread(target=_work, daemon=True).start()

    def set_toxicity(self, enabled: bool) -> None:
        self.app_delegate._controller.set_toxicity_enabled(enabled)
        self._rescan_all()

    def set_toxicity_threshold(self, thr: float) -> None:
        self.app_delegate._controller.set_toxicity_enabled(
            self.app_delegate._privacy.toxicity_detector.enabled, threshold=thr
        )
        self._rescan_all()

    def apply_preset_cyberbullying(self) -> None:
        self.app_delegate.apply_profile_all("content_guard")
        self.app_delegate.apply_motion_shield_all(True)
        self._rescan_all()

    def apply_preset_combo(self) -> None:
        self.app_delegate.apply_profile_all("developer")
        self.app_delegate._controller.set_toxicity_enabled(True)
        self.app_delegate.apply_window_shield_all(True)
        self.app_delegate.apply_motion_shield_all(True)
        self._rescan_all()

    def apply_preset_reset(self) -> None:
        self.app_delegate.apply_profile_all("developer")
        self.app_delegate._controller.set_toxicity_enabled(False)
        self._rescan_all()
