import contextlib
import functools
import http.server
import threading
from pathlib import Path

import pytest


playwright_sync = pytest.importorskip("playwright.sync_api")


class _QuietStaticHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, _format, *args):
        return


@pytest.fixture
def static_repo_server():
    root = Path(__file__).resolve().parents[1]
    handler = functools.partial(_QuietStaticHandler, directory=str(root))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@contextlib.contextmanager
def _browser_page(base_url):
    try:
        playwright = playwright_sync.sync_playwright().start()
        browser = playwright.chromium.launch()
    except Exception as exc:
        pytest.skip(f"Playwright browser unavailable: {exc}")
    try:
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(base_url)
        yield page
    finally:
        browser.close()
        playwright.stop()


def _install_editor(page, base_url, *, lines_per_section=1):
    return page.evaluate(
        """async ({ moduleUrl, linesPerSection }) => {
          const observers = [];
          class ControlledIntersectionObserver {
            constructor(callback) {
              this.callback = callback;
              this.targets = new Set();
              observers.push(this);
            }
            observe(target) { this.targets.add(target); }
            unobserve(target) { this.targets.delete(target); }
            disconnect() { this.targets.clear(); }
            trigger(targets = [...this.targets]) {
              this.callback(targets.map((target) => ({ target, isIntersecting: true })));
            }
          }
          window.IntersectionObserver = ControlledIntersectionObserver;
          document.body.innerHTML = `
            <select data-template><option data-template-mode="structured" selected>Structured</option></select>
            <div data-latest data-latest-generated-id="doc-1" data-latest-generated-mode="structured"></div>
            <div data-structured-panel hidden><div data-structured-sections></div></div>
            <div data-freeform-panel hidden><div data-freeform-rows></div></div>
            <button data-copy-all></button><div data-toolbar></div><div data-status></div><div data-badge></div>`;
          const dom = {
            generateOutputTemplateSelect: document.querySelector('[data-template]'),
            generatedStructuredPanel: document.querySelector('[data-structured-panel]'),
            generatedStructuredSections: document.querySelector('[data-structured-sections]'),
            generatedFreeformPanel: document.querySelector('[data-freeform-panel]'),
            generatedFreeformRows: document.querySelector('[data-freeform-rows]'),
            copyStructuredLinesButton: document.querySelector('[data-copy-all]'),
            latestGeneratedOutput: document.querySelector('[data-latest]'),
            noteEditorToolbar: document.querySelector('[data-toolbar]'),
            structuredCopyStatus: document.querySelector('[data-status]'),
            templateModeBadge: document.querySelector('[data-badge]'),
          };
          const { createStructuredEditor } = await import(moduleUrl);
          const editor = createStructuredEditor({
            dom,
            structuredSectionDefinitions: [],
            getTranscriptId: () => 'transcript-1',
            getDraftText: () => '',
            getTranscriptWaitingForText: () => false,
            syncGenerationAvailability: () => {},
            onNoteEditorChanged: () => {},
          });
          const makeLines = (prefix) => Array.from(
            { length: linesPerSection },
            (_, index) => `${prefix} ${index} with enough text to edit`
          ).join('\\n');
          editor.renderGeneratedOutput({
            id: 'doc-1',
            status: 'ready',
            kind: 'generated_note',
            document_mode: 'structured',
            structured_section_definitions_json: { sections: [
              { section_key: 'history', section_label: 'History', section_order: 0 },
              { section_key: 'examination', section_label: 'Examination', section_order: 1 },
            ] },
            sections: [
              { section_key: 'history', edited_text: makeLines('History') },
              { section_key: 'examination', edited_text: makeLines('Examination') },
            ],
          });
          window.testEditor = editor;
          window.testObservers = observers;
          return true;
        }""",
        {
            "moduleUrl": f"{base_url}/app/static/js/transcribe/structured.js",
            "linesPerSection": lines_per_section,
        },
    )


def _install_freeform_editor(page, base_url, *, line_count=376):
    return page.evaluate(
        """async ({ moduleUrl, lineCount }) => {
          window.IntersectionObserver = class {
            observe() {}
            unobserve() {}
            disconnect() {}
          };
          document.body.innerHTML = `
            <select data-template><option data-template-mode="freeform" selected>Freeform</option></select>
            <div data-latest data-latest-generated-id="doc-1" data-latest-generated-mode="freeform"></div>
            <div data-structured-panel hidden><div data-structured-sections></div></div>
            <div data-freeform-panel hidden><div data-freeform-rows></div></div>
            <button data-copy-all></button><div data-toolbar></div><div data-status></div><div data-badge></div>`;
          const dom = {
            generateOutputTemplateSelect: document.querySelector('[data-template]'),
            generatedStructuredPanel: document.querySelector('[data-structured-panel]'),
            generatedStructuredSections: document.querySelector('[data-structured-sections]'),
            generatedFreeformPanel: document.querySelector('[data-freeform-panel]'),
            generatedFreeformRows: document.querySelector('[data-freeform-rows]'),
            copyStructuredLinesButton: document.querySelector('[data-copy-all]'),
            latestGeneratedOutput: document.querySelector('[data-latest]'),
            noteEditorToolbar: document.querySelector('[data-toolbar]'),
            structuredCopyStatus: document.querySelector('[data-status]'),
            templateModeBadge: document.querySelector('[data-badge]'),
          };
          const originalAddEventListener = EventTarget.prototype.addEventListener;
          let statementControlListenerAdds = 0;
          EventTarget.prototype.addEventListener = function(type, listener, options) {
            if (this instanceof HTMLElement && this.matches(
              '[data-freeform-note-row], [data-freeform-note-input], [data-freeform-note-checkbox]'
            )) {
              statementControlListenerAdds += 1;
            }
            return originalAddEventListener.call(this, type, listener, options);
          };
          try {
            const { createStructuredEditor } = await import(moduleUrl);
            const editor = createStructuredEditor({
              dom,
              structuredSectionDefinitions: [],
              getTranscriptId: () => 'transcript-1',
              getDraftText: () => '',
              getTranscriptWaitingForText: () => false,
              syncGenerationAvailability: () => {},
              onNoteEditorChanged: () => {},
            });
            editor.renderGeneratedOutput({
              id: 'doc-1',
              status: 'ready',
              kind: 'generated_note',
              document_mode: 'freeform',
              edited_output_text: Array.from(
                { length: lineCount },
                (_, index) => `Freeform line ${index}`
              ).join('\\n'),
            });
            window.testEditor = editor;
            window.testStatementControlListenerAdds = statementControlListenerAdds;
          } finally {
            EventTarget.prototype.addEventListener = originalAddEventListener;
          }
          return true;
        }""",
        {
            "moduleUrl": f"{base_url}/app/static/js/transcribe/structured.js",
            "lineCount": line_count,
        },
    )


@pytest.mark.parametrize("mode", ["structured", "freeform"])
def test_drag_preview_is_not_serialized_by_pending_autosave(static_repo_server, mode):
    with _browser_page(static_repo_server) as page:
        if mode == "structured":
            _install_editor(page, static_repo_server, lines_per_section=2)
        else:
            _install_freeform_editor(page, static_repo_server, line_count=2)
            page.locator("[data-freeform-rows]").evaluate(
                "(rows) => rows.setAttribute('data-generated-freeform-rows', '')"
            )
        page.add_style_tag(content="""
            [data-structured-statement-row], [data-freeform-note-row] {
                display: flex; align-items: center; height: 64px;
            }
            [data-statement-drag-handle] { width: 32px; height: 32px; touch-action: none; }
        """)
        page.add_script_tag(url=f"{static_repo_server}/app/static/vendor/sortable/Sortable.min.js")
        before = page.evaluate(
            """async ({ baseUrl, mode }) => {
              const { attachNoteReordering } = await import(
                `${baseUrl}/app/static/js/transcribe/reorder.js`
              );
              const { createAutosaveController } = await import(
                `${baseUrl}/app/static/js/transcribe/autosaveController.js`
              );
              const editor = window.testEditor;
              const serialize = () => {
                const payload = editor.serializeCurrentNoteEditor({ mode });
                return mode === 'structured'
                  ? payload.sections.flatMap(section => section.text.split('\\n'))
                  : payload.edited_output_text.split('\\n');
              };
              let pendingSave;
              let dirty = true;
              window.noteSaves = [];
              window.runPendingSave = () => pendingSave();
              const autosave = createAutosaveController({
                isDirty: () => dirty,
                timers: {
                  setTimeout: (callback) => { pendingSave = callback; return 1; },
                  clearTimeout: () => { pendingSave = null; },
                },
                save: () => {
                  const lines = serialize();
                  window.noteSaves.push(lines);
                  dirty = false;
                  return lines;
                },
              });
              const notify = editor.notifyNoteRowsChanged;
              editor.notifyNoteRowsChanged = (options) => {
                notify(options);
                dirty = true;
                autosave.markDirty();
              };
              attachNoteReordering({ structuredEditor: editor });
              autosave.markDirty();
              return serialize();
            }""",
            {"baseUrl": static_repo_server, "mode": mode},
        )

        handles = page.locator("[data-statement-drag-handle]:visible")
        source = handles.nth(0).bounding_box()
        target = handles.nth(1).bounding_box()
        x = source["x"] + source["width"] / 2
        start_y = source["y"] + source["height"] / 2
        target_y = target["y"] + target["height"]
        cdp = page.context.new_cdp_session(page)
        cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": start_y}]})
        cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x, "y": start_y + 10}]})
        page.locator(".sortable-fallback").wait_for()
        cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x, "y": target_y}]})
        page.evaluate("runPendingSave()")
        page.wait_for_function("noteSaves.length === 1")
        assert sorted(page.evaluate("noteSaves[0]")) == sorted(before)

        page.wait_for_function(
            """() => document.querySelector('.statement-row--drag-ghost')?.previousElementSibling
                ?.matches('[data-structured-statement-row], [data-freeform-note-row]')"""
        )
        cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        page.locator(".sortable-fallback").wait_for(state="detached")
        page.evaluate("runPendingSave()")
        page.wait_for_function("noteSaves.length === 2")
        assert page.evaluate("noteSaves[1]") == [before[1], before[0], *before[2:]]


def test_split_placeholder_uses_the_existing_generation_screen(static_repo_server):
    with _browser_page(static_repo_server) as page:
        _install_editor(page, static_repo_server)
        before_row_counts = page.evaluate(
            """() => window.testEditor.renderGeneratedOutput({
              id: 'split-placeholder:transcript-1:topic-1',
              kind: 'split_placeholder',
              split_placeholder: true,
              status: 'processing',
              split_generation_phase: 'verifying',
              document_mode: 'freeform',
            })""",
        )
        loading = page.locator('[data-latest] .note-generation-loading')
        assert loading.is_visible()
        assert 'Checking your split notes...' in loading.inner_text()


def test_structured_context_uses_rendered_sections_and_returns_empty_when_unselected(static_repo_server):
    with _browser_page(static_repo_server) as page:
        _install_editor(page, static_repo_server)
        context = page.evaluate(
            """() => {
              const rows = [...document.querySelectorAll('[data-structured-statement-row]')];
              const selected = window.testEditor.collectStructuredContext();
              rows.forEach((row) => {
                row.querySelector('[data-structured-line-checkbox]').checked = false;
              });
              return { selected, empty: window.testEditor.collectStructuredContext() };
            }"""
        )

    assert context["selected"] == {
        "history": ["History 0 with enough text to edit"],
        "examination": ["Examination 0 with enough text to edit"],
    }
    assert context["empty"] == {}


def test_editing_a_moved_row_relocks_its_destination_section(static_repo_server):
    with _browser_page(static_repo_server) as page:
        _install_editor(page, static_repo_server)
        page.wait_for_timeout(50)

        result = page.evaluate(
            """async () => {
              const sections = [...document.querySelectorAll('[data-generated-structured-section]')];
              const sourceRows = sections[0].querySelector('[data-generated-structured-section-rows]');
              const destinationRows = sections[1].querySelector('[data-generated-structured-section-rows]');
              const movedRow = sourceRows.querySelector('[data-structured-statement-row]');
              destinationRows.appendChild(movedRow);
              window.testEditor.notifyNoteRowsChanged({ mode: 'structured' });
              await new Promise((resolve) => requestAnimationFrame(resolve));
              await new Promise((resolve) => requestAnimationFrame(resolve));

              window.testObservers.forEach((observer) => observer.trigger());
              const beforeEdit = window.testEditor.noteCopyReviewBlocker({ section: sections[1] });
              const input = movedRow.querySelector('[data-structured-line-input]');
              input.value += ' changed';
              input.dispatchEvent(new Event('input', { bubbles: true }));
              const afterEdit = window.testEditor.noteCopyReviewBlocker({ section: sections[1] });
              return { beforeEdit, afterEdit };
            }"""
        )

    assert result["beforeEdit"] is None
    assert "Scroll to the bottom" in result["afterEdit"]


def test_copy_review_unlocks_when_final_structured_row_reaches_viewport(static_repo_server):
    with _browser_page(static_repo_server) as page:
        _install_editor(page, static_repo_server)
        page.wait_for_timeout(50)

        result = page.evaluate(
            """async () => {
              const section = document.querySelector('[data-generated-structured-section]');
              const finalRow = section.querySelector('[data-structured-statement-row]:last-child');
              const input = finalRow.querySelector('[data-structured-line-input]');
              const sectionRect = {
                bottom: 930, height: 930, left: 0, right: 500, top: 0, width: 500,
              };
              const rowRect = {
                bottom: 899, height: 40, left: 0, right: 500, top: 859, width: 500,
              };
              section.getBoundingClientRect = () => sectionRect;
              section.getClientRects = () => [sectionRect];
              finalRow.getBoundingClientRect = () => rowRect;
              finalRow.getClientRects = () => [rowRect];

              input.value += ' changed';
              input.dispatchEvent(new Event('input', { bubbles: true }));
              await new Promise((resolve) => requestAnimationFrame(resolve));
              await new Promise((resolve) => requestAnimationFrame(resolve));

              const copyObserver = window.testObservers.find((observer) => observer.targets.has(section));
              copyObserver.trigger([section]);
              return {
                blocker: window.testEditor.noteCopyReviewBlocker({ section }),
                sectionBottom: sectionRect.bottom,
                finalRowBottom: rowRect.bottom,
                viewportHeight: window.innerHeight,
              };
            }"""
        )

    assert result["sectionBottom"] > result["viewportHeight"]
    assert result["finalRowBottom"] <= result["viewportHeight"]
    assert result["blocker"] is None


def test_copy_review_uses_the_clipping_scroll_container_bottom(static_repo_server):
    with _browser_page(static_repo_server) as page:
        _install_editor(page, static_repo_server)
        page.wait_for_timeout(50)

        result = page.evaluate(
            """async () => {
              const section = document.querySelector('[data-generated-structured-section]');
              const finalRow = section.querySelector('[data-structured-statement-row]:last-child');
              const input = finalRow.querySelector('[data-structured-line-input]');
              const scrollContainer = document.createElement('div');
              scrollContainer.style.overflowY = 'auto';
              section.parentElement.insertBefore(scrollContainer, section);
              scrollContainer.appendChild(section);
              Object.defineProperties(scrollContainer, {
                clientHeight: { configurable: true, value: 600 },
                clientTop: { configurable: true, value: 0 },
              });
              const scrollRect = {
                bottom: 700, height: 600, left: 0, right: 500, top: 100, width: 500,
              };
              const sectionRect = {
                bottom: 850, height: 850, left: 0, right: 500, top: 0, width: 500,
              };
              let finalRowBottom = 750;
              scrollContainer.getBoundingClientRect = () => scrollRect;
              section.getBoundingClientRect = () => sectionRect;
              section.getClientRects = () => [sectionRect];
              finalRow.getBoundingClientRect = () => ({
                bottom: finalRowBottom,
                height: 40,
                left: 0,
                right: 500,
                top: finalRowBottom - 40,
                width: 500,
              });
              finalRow.getClientRects = () => [finalRow.getBoundingClientRect()];

              input.value += ' changed';
              input.dispatchEvent(new Event('input', { bubbles: true }));
              await new Promise((resolve) => requestAnimationFrame(resolve));
              await new Promise((resolve) => requestAnimationFrame(resolve));

              const copyObserver = window.testObservers.find((observer) => observer.targets.has(section));
              copyObserver.trigger([section]);
              const beforeRowReachesContainerBottom = window.testEditor.noteCopyReviewBlocker({ section });
              finalRowBottom = 700;
              copyObserver.trigger([section]);
              return {
                beforeRowReachesContainerBottom,
                afterRowReachesContainerBottom: window.testEditor.noteCopyReviewBlocker({ section }),
                finalRowBottom,
                scrollContainerBottom: scrollRect.bottom,
                viewportHeight: window.innerHeight,
              };
            }"""
        )

    assert result["scrollContainerBottom"] < result["viewportHeight"]
    assert "Scroll to the bottom" in result["beforeRowReachesContainerBottom"]
    assert result["afterRowReachesContainerBottom"] is None


def test_copy_review_rechecks_a_short_section_after_selection_changes(static_repo_server):
    with _browser_page(static_repo_server) as page:
        _install_editor(page, static_repo_server)
        page.wait_for_timeout(50)

        result = page.evaluate(
            """async () => {
              const section = document.querySelector('[data-generated-structured-section]');
              const finalRow = section.querySelector('[data-structured-statement-row]:last-child');
              const input = finalRow.querySelector('[data-structured-line-input]');
              const checkbox = finalRow.querySelector('[data-structured-line-checkbox]');
              const sectionRect = {
                bottom: 100, height: 100, left: 0, right: 500, top: 0, width: 500,
              };
              const rowRect = {
                bottom: 100, height: 40, left: 0, right: 500, top: 60, width: 500,
              };
              section.getBoundingClientRect = () => sectionRect;
              section.getClientRects = () => [sectionRect];
              finalRow.getBoundingClientRect = () => rowRect;
              finalRow.getClientRects = () => [rowRect];

              input.value += ' changed';
              input.dispatchEvent(new Event('input', { bubbles: true }));
              await new Promise((resolve) => requestAnimationFrame(resolve));
              await new Promise((resolve) => requestAnimationFrame(resolve));
              const copyObserver = window.testObservers.find((observer) => observer.targets.has(section));
              copyObserver.trigger([section]);
              const beforeSelectionChange = window.testEditor.noteCopyReviewBlocker({ section });

              checkbox.checked = false;
              checkbox.dispatchEvent(new Event('change', { bubbles: true }));
              await new Promise((resolve) => requestAnimationFrame(resolve));
              await new Promise((resolve) => requestAnimationFrame(resolve));
              return {
                beforeSelectionChange,
                afterSelectionChange: window.testEditor.noteCopyReviewBlocker({ section }),
              };
            }"""
        )

    assert result["beforeSelectionChange"] is None
    assert result["afterSelectionChange"] is None


def test_copy_stays_locked_until_deferred_rows_are_laid_out(static_repo_server):
    with _browser_page(static_repo_server) as page:
        _install_editor(page, static_repo_server, lines_per_section=81)
        page.wait_for_function(
            """() => window.testObservers?.some((observer) =>
              [...observer.targets].some((target) => target instanceof HTMLTextAreaElement)
            )"""
        )
        page.wait_for_function(
            """() => {
              const sections = [...document.querySelectorAll('[data-generated-structured-section]')];
              const section = sections[1];
              return window.testObservers?.some((observer) => observer.targets.has(section));
            }"""
        )

        result = page.evaluate(
            """() => {
              const sections = [...document.querySelectorAll('[data-generated-structured-section]')];
              const section = sections[1];
              const finalRow = section.querySelector('[data-structured-statement-row]:last-child');
              section.getBoundingClientRect = () => ({
                bottom: 100, height: 100, left: 0, right: 500, top: 0, width: 500,
              });
              finalRow.getBoundingClientRect = () => ({
                bottom: 100, height: 40, left: 0, right: 500, top: 60, width: 500,
              });
              finalRow.getClientRects = () => [finalRow.getBoundingClientRect()];
              const autosizeObserver = window.testObservers.find((observer) =>
                [...observer.targets].some((target) => target instanceof HTMLTextAreaElement)
              );
              const copyObserver = window.testObservers.find((observer) => observer.targets.has(section));
              const deferredInSection = [...autosizeObserver.targets].filter((target) => section.contains(target));

              copyObserver.trigger([section]);
              const whileDeferred = window.testEditor.noteCopyReviewBlocker({ section });
              autosizeObserver.trigger(deferredInSection);
              copyObserver.trigger([section]);
              const whileEarlierSectionDeferred = window.testEditor.noteCopyReviewBlocker({ section });
              autosizeObserver.trigger();
              copyObserver.trigger([section]);
              const afterLayout = window.testEditor.noteCopyReviewBlocker({ section });
              return { whileDeferred, whileEarlierSectionDeferred, afterLayout, deferredCount: deferredInSection.length };
            }"""
        )

    assert result["deferredCount"] > 0
    assert "Scroll to the bottom" in result["whileDeferred"]
    assert "Scroll to the bottom" in result["whileEarlierSectionDeferred"]
    assert result["afterLayout"] is None


def test_long_freeform_note_keeps_row_editing_without_per_row_event_bindings(static_repo_server):
    with _browser_page(static_repo_server) as page:
        _install_freeform_editor(page, static_repo_server)
        page.wait_for_timeout(50)

        result = page.evaluate(
            """() => {
              const rows = [...document.querySelectorAll('[data-freeform-note-row]')];
              const editedRow = rows[200];
              const input = editedRow.querySelector('[data-freeform-note-input]');
              const checkbox = editedRow.querySelector('[data-freeform-note-checkbox]');
              input.value = 'Changed freeform line';
              input.dispatchEvent(new Event('input', { bubbles: true }));
              checkbox.checked = false;
              checkbox.dispatchEvent(new Event('change', { bubbles: true }));
              input.dispatchEvent(new KeyboardEvent('keydown', {
                bubbles: true,
                cancelable: true,
                key: 'Enter',
              }));
              const countAfterAdd = document.querySelectorAll('[data-freeform-note-row]').length;
              const addedRow = editedRow.nextElementSibling;
              const addedInput = addedRow.querySelector('[data-freeform-note-input]');
              addedInput.dispatchEvent(new KeyboardEvent('keydown', {
                bubbles: true,
                cancelable: true,
                key: 'Backspace',
              }));

              const nextInput = rows[201].querySelector('[data-freeform-note-input]');
              rows[201].querySelector('.statement-content').dispatchEvent(new MouseEvent('click', { bubbles: true }));
              const rowClickFocused = document.activeElement === nextInput;
              nextInput.setSelectionRange(nextInput.value.length, nextInput.value.length);
              nextInput.dispatchEvent(new KeyboardEvent('keydown', {
                bubbles: true,
                cancelable: true,
                key: 'ArrowDown',
              }));
              return {
                listenerAdds: window.testStatementControlListenerAdds,
                lineCount: document.querySelectorAll('[data-freeform-note-row]').length,
                countAfterAdd,
                rowUnchecked: editedRow.classList.contains('is-unchecked'),
                rowClickFocused,
                arrowFocusedNext: document.activeElement === rows[202].querySelector('[data-freeform-note-input]'),
                editedOutput: window.testEditor.serializeCurrentNoteEditor().edited_output_text,
              };
            }"""
        )

    assert result["listenerAdds"] == 0
    assert result["countAfterAdd"] == 377
    assert result["lineCount"] == 376
    assert result["rowUnchecked"] is True
    assert result["rowClickFocused"] is True
    assert result["arrowFocusedNext"] is True
    assert "Changed freeform line" in result["editedOutput"]


@pytest.mark.parametrize(
    ("mode", "value", "selection_start", "selection_end", "expected"),
    [
        ("structured", "before after", 6, 6, ("before", " after")),
        ("structured", "at end", 6, 6, ("at end", "")),
        ("structured", "before selected after", 7, 16, ("before ", "after")),
        ("freeform", "before after", 6, 6, ("before", " after")),
        ("freeform", "at end", 6, 6, ("at end", "")),
        ("freeform", "before selected after", 7, 16, ("before ", "after")),
    ],
)
def test_enter_splits_note_line_updates_draft_and_focuses_new_line(
    static_repo_server, mode, value, selection_start, selection_end, expected
):
    with _browser_page(static_repo_server) as page:
        if mode == "structured":
            _install_editor(page, static_repo_server)
            row_selector = "[data-structured-statement-row]"
            input_selector = "[data-structured-line-input]"
            checkbox_selector = "[data-structured-line-checkbox]"
        else:
            _install_freeform_editor(page, static_repo_server, line_count=2)
            row_selector = "[data-freeform-note-row]"
            input_selector = "[data-freeform-note-input]"
            checkbox_selector = "[data-freeform-note-checkbox]"

        result = page.evaluate(
            """({ rowSelector, inputSelector, checkboxSelector, value, selectionStart, selectionEnd, mode }) => {
              const row = document.querySelector(rowSelector);
              const input = row.querySelector(inputSelector);
              const checkbox = row.querySelector(checkboxSelector);
              checkbox.checked = false;
              input.value = value;
              input.setSelectionRange(selectionStart, selectionEnd);
              input.focus();
              input.dispatchEvent(new KeyboardEvent('keydown', {
                bubbles: true, cancelable: true, key: 'Enter',
              }));
              const nextRow = row.nextElementSibling;
              const nextInput = nextRow.querySelector(inputSelector);
              return new Promise((resolve) => requestAnimationFrame(() => resolve({
                values: [input.value, nextInput.value],
                checked: [checkbox.checked, nextRow.querySelector(checkboxSelector).checked],
                activeInput: document.activeElement === nextInput,
                selection: [nextInput.selectionStart, nextInput.selectionEnd],
                serialized: window.testEditor.serializeCurrentNoteEditor({ mode }),
              })));
            }""",
            {
                "rowSelector": row_selector,
                "inputSelector": input_selector,
                "checkboxSelector": checkbox_selector,
                "value": value,
                "selectionStart": selection_start,
                "selectionEnd": selection_end,
                "mode": mode,
            },
        )

    assert result["values"] == list(expected)
    assert result["checked"] == [False, False]
    assert result["activeInput"] is True
    assert result["selection"] == [0, 0]
    expected_saved_text = "\n".join(part.strip() for part in expected if part.strip())
    if mode == "structured":
        assert result["serialized"]["sections"][0]["text"] == expected_saved_text
    else:
        assert result["serialized"]["edited_output_text"] == "\n".join(
            part for part in (expected_saved_text, "Freeform line 1") if part
        )


@pytest.mark.parametrize("mode", ["structured", "freeform"])
def test_backspace_at_line_start_merges_with_previous_line_and_preserves_cursor_and_draft(
    static_repo_server, mode
):
    with _browser_page(static_repo_server) as page:
        if mode == "structured":
            _install_editor(page, static_repo_server, lines_per_section=2)
            row_selector = "[data-structured-statement-row]"
            input_selector = "[data-structured-line-input]"
            checkbox_selector = "[data-structured-line-checkbox]"
        else:
            _install_freeform_editor(page, static_repo_server, line_count=2)
            row_selector = "[data-freeform-note-row]"
            input_selector = "[data-freeform-note-input]"
            checkbox_selector = "[data-freeform-note-checkbox]"

        initial_row_count = page.evaluate(
            """({ rowSelector, inputSelector, checkboxSelector, mode }) => {
              const rows = [...document.querySelectorAll(rowSelector)];
              rows[0].querySelector(inputSelector).value = 'Previous';
              rows[0].querySelector(checkboxSelector).checked = false;
              rows[1].querySelector(inputSelector).value = ' current';
              rows[1].querySelector(checkboxSelector).checked = true;
              const current = rows[1].querySelector(inputSelector);
              current.focus();
              current.setSelectionRange(0, 0);
              const rowRoot = mode === 'structured'
                ? document.querySelector('[data-generated-structured-section]')
                : document;
              return rowRoot.querySelectorAll(rowSelector).length;
            }""",
            {
                "rowSelector": row_selector,
                "inputSelector": input_selector,
                "checkboxSelector": checkbox_selector,
                "mode": mode,
            },
        )
        page.keyboard.press("Backspace")
        result = page.evaluate(
            """({ rowSelector, inputSelector, checkboxSelector, mode }) => new Promise((resolve) => {
              requestAnimationFrame(() => {
                const rowRoot = mode === 'structured'
                  ? document.querySelector('[data-generated-structured-section]')
                  : document;
                const rows = [...rowRoot.querySelectorAll(rowSelector)];
                const input = rows[0].querySelector(inputSelector);
                resolve({
                  rowCount: rows.length,
                  value: input.value,
                  checked: rows[0].querySelector(checkboxSelector).checked,
                  activeInput: document.activeElement === input,
                  selection: [input.selectionStart, input.selectionEnd],
                  serialized: window.testEditor.serializeCurrentNoteEditor({ mode }),
                });
              });
            })""",
            {
                "rowSelector": row_selector,
                "inputSelector": input_selector,
                "checkboxSelector": checkbox_selector,
                "mode": mode,
            },
        )

    assert result["rowCount"] == initial_row_count - 1
    assert result["value"] == "Previous current"
    assert result["checked"] is False
    assert result["activeInput"] is True
    assert result["selection"] == [8, 8]
    if mode == "structured":
        assert result["serialized"]["sections"][0]["text"] == "Previous current"
    else:
        assert result["serialized"]["edited_output_text"] == "Previous current"


def test_backspace_at_structured_section_start_does_not_merge_across_sections(static_repo_server):
    with _browser_page(static_repo_server) as page:
        _install_editor(page, static_repo_server)
        before_row_counts = page.evaluate(
            """() => {
              const sections = [...document.querySelectorAll('[data-generated-structured-section]')];
              const previous = sections[0].querySelector('[data-structured-line-input]');
              const current = sections[1].querySelector('[data-structured-line-input]');
              previous.value = 'History';
              current.value = 'Examination';
              const beforeRowCounts = sections.map((section) => section.querySelectorAll('[data-structured-statement-row]').length);
              current.focus();
              current.setSelectionRange(0, 0);
              return beforeRowCounts;
            }"""
        )
        page.keyboard.press("Backspace")
        result = page.evaluate(
            """(beforeRowCounts) => {
              const sections = [...document.querySelectorAll('[data-generated-structured-section]')];
              return {
                values: sections.map((section) => section.querySelector('[data-structured-line-input]').value),
                rowCounts: sections.map((section) => section.querySelectorAll('[data-structured-statement-row]').length),
                beforeRowCounts,
              };
            }""",
            before_row_counts,
        )

    assert result["values"] == ["History", "Examination"]
    assert result["rowCounts"] == result["beforeRowCounts"]


@pytest.mark.parametrize("mode", ["structured", "freeform"])
@pytest.mark.parametrize(("current_value", "next_value"), [("Current", " next"), ("Current", ""), ("", "Next")])
def test_delete_at_line_end_merges_with_next_line_and_preserves_cursor_checkbox_and_draft(
    static_repo_server, mode, current_value, next_value
):
    with _browser_page(static_repo_server) as page:
        if mode == "structured":
            _install_editor(page, static_repo_server, lines_per_section=2)
            row_selector = "[data-structured-statement-row]"
            input_selector = "[data-structured-line-input]"
            checkbox_selector = "[data-structured-line-checkbox]"
        else:
            _install_freeform_editor(page, static_repo_server, line_count=2)
            row_selector = "[data-freeform-note-row]"
            input_selector = "[data-freeform-note-input]"
            checkbox_selector = "[data-freeform-note-checkbox]"

        initial_row_count = page.evaluate(
            """({ rowSelector, inputSelector, checkboxSelector, currentValue, nextValue }) => {
              const rows = [...document.querySelectorAll(rowSelector)];
              const current = rows[0].querySelector(inputSelector);
              current.value = currentValue;
              rows[0].querySelector(checkboxSelector).checked = false;
              rows[1].querySelector(inputSelector).value = nextValue;
              rows[1].querySelector(checkboxSelector).checked = true;
              current.focus();
              current.setSelectionRange(current.value.length, current.value.length);
              const rowRoot = current.closest('[data-generated-structured-section]') || document;
              return rowRoot.querySelectorAll(rowSelector).length;
            }""",
            {
                "rowSelector": row_selector,
                "inputSelector": input_selector,
                "checkboxSelector": checkbox_selector,
                "currentValue": current_value,
                "nextValue": next_value,
            },
        )
        page.keyboard.press("Delete")
        result = page.evaluate(
            """({ rowSelector, inputSelector, checkboxSelector, mode }) => new Promise((resolve) => {
              requestAnimationFrame(() => {
                const input = document.activeElement;
                const rowRoot = mode === 'structured'
                  ? input.closest('[data-generated-structured-section]')
                  : document;
                const rows = [...rowRoot.querySelectorAll(rowSelector)];
                const mergedInput = rows[0].querySelector(inputSelector);
                resolve({
                  rowCount: rows.length,
                  value: mergedInput.value,
                  checked: rows[0].querySelector(checkboxSelector).checked,
                  activeInput: document.activeElement === mergedInput,
                  selection: [mergedInput.selectionStart, mergedInput.selectionEnd],
                  serialized: window.testEditor.serializeCurrentNoteEditor({ mode }),
                });
              });
            })""",
            {
                "rowSelector": row_selector,
                "inputSelector": input_selector,
                "checkboxSelector": checkbox_selector,
                "mode": mode,
            },
        )

    assert result["rowCount"] == initial_row_count - 1
    assert result["value"] == current_value + next_value
    assert result["checked"] is False
    assert result["activeInput"] is True
    assert result["selection"] == [len(current_value), len(current_value)]
    if mode == "structured":
        assert result["serialized"]["sections"][0]["text"] == (current_value + next_value).strip()
    else:
        assert result["serialized"]["edited_output_text"] == current_value + next_value


def test_delete_at_structured_section_end_does_not_merge_across_sections(static_repo_server):
    with _browser_page(static_repo_server) as page:
        _install_editor(page, static_repo_server)
        before_row_counts = page.evaluate(
            """() => {
              const sections = [...document.querySelectorAll('[data-generated-structured-section]')];
              const current = [...sections[0].querySelectorAll('[data-structured-line-input]')].at(-1);
              const next = sections[1].querySelector('[data-structured-line-input]');
              current.value = 'History';
              next.value = 'Examination';
              current.focus();
              current.setSelectionRange(current.value.length, current.value.length);
              return sections.map((section) => section.querySelectorAll('[data-structured-statement-row]').length);
            }"""
        )
        page.keyboard.press("Delete")
        result = page.evaluate(
            """() => {
              const sections = [...document.querySelectorAll('[data-generated-structured-section]')];
              const current = [...sections[0].querySelectorAll('[data-structured-line-input]')].at(-1);
              const next = sections[1].querySelector('[data-structured-line-input]');
              return {
                rowCounts: sections.map((section) => section.querySelectorAll('[data-structured-statement-row]').length),
                values: [current.value, next.value],
                selection: [current.selectionStart, current.selectionEnd],
              };
            }"""
        )

    assert result["values"] == ["History", "Examination"]
    assert result["rowCounts"] == before_row_counts
    assert result["selection"] == [7, 7]


def test_delete_at_final_freeform_line_end_keeps_native_noop(static_repo_server):
    with _browser_page(static_repo_server) as page:
        _install_freeform_editor(page, static_repo_server, line_count=1)
        page.evaluate(
            """() => {
              const input = document.querySelector('[data-freeform-note-input]');
              input.value = 'Final line';
              input.focus();
              input.setSelectionRange(input.value.length, input.value.length);
            }"""
        )
        page.keyboard.press("Delete")
        result = page.evaluate(
            """() => {
              const input = document.querySelector('[data-freeform-note-input]');
              return { value: input.value, selection: [input.selectionStart, input.selectionEnd] };
            }"""
        )

    assert result == {"value": "Final line", "selection": [10, 10]}


def test_clicking_blank_freeform_editor_space_focuses_last_line(static_repo_server):
    with _browser_page(static_repo_server) as page:
        _install_freeform_editor(page, static_repo_server, line_count=2)
        result = page.evaluate(
            """() => {
              const output = document.querySelector('[data-latest]');
              output.dataset.latestGeneratedKind = 'generated_note';
              output.dataset.latestGeneratedStatus = 'ready';
              output.dataset.latestGeneratedMode = 'freeform';
              const rows = document.querySelector('[data-freeform-rows]');
              rows.setAttribute('data-generated-freeform-rows', '');
              const blankRow = document.createElement('article');
              blankRow.className = 'statement-row freeform-note-row is-blank-line';
              blankRow.setAttribute('data-freeform-note-row', '');
              blankRow.innerHTML = '<div class="statement-checkbox"><input type="checkbox" data-freeform-note-checkbox></div><div class="statement-content"><textarea data-freeform-note-input></textarea></div>';
              rows.appendChild(blankRow);
              rows.click();
              const inputs = [...rows.querySelectorAll('[data-freeform-note-row] [data-freeform-note-input]')];
              const input = inputs.at(-2);
              return {
                focusedLastLine: document.activeElement === input,
                trailingBlankRowPresent: inputs.at(-1).value === '',
                selection: [input.selectionStart, input.selectionEnd],
                valueLength: input.value.length,
              };
            }"""
        )

    assert result["focusedLastLine"] is True
    assert result["trailingBlankRowPresent"] is True
    assert result["selection"] == [result["valueLength"], result["valueLength"]]


@pytest.mark.parametrize(
    ("selection_start", "selection_end", "expected_value", "expected_cursor"),
    [(5, 5, "alphabeta", 5), (0, 5, " beta", 0)],
)
def test_delete_away_from_collapsed_line_end_keeps_native_editing(
    static_repo_server, selection_start, selection_end, expected_value, expected_cursor
):
    with _browser_page(static_repo_server) as page:
        _install_freeform_editor(page, static_repo_server, line_count=2)
        page.evaluate(
            """({ selectionStart, selectionEnd }) => {
              const input = document.querySelector('[data-freeform-note-input]');
              input.value = 'alpha beta';
              input.focus();
              input.setSelectionRange(selectionStart, selectionEnd);
            }""",
            {"selectionStart": selection_start, "selectionEnd": selection_end},
        )
        page.keyboard.press("Delete")
        result = page.evaluate(
            """() => {
              const input = document.querySelector('[data-freeform-note-input]');
              return { value: input.value, selection: [input.selectionStart, input.selectionEnd] };
            }"""
        )

    assert result == {"value": expected_value, "selection": [expected_cursor, expected_cursor]}


@pytest.mark.parametrize(
    ("mode", "selection_start", "selection_end", "expected_value", "expected_cursor"),
    [
        ("structured", 6, 6, "alphabeta", 5),
        ("structured", 0, 5, " beta", 0),
        ("freeform", 6, 6, "alphabeta", 5),
        ("freeform", 0, 5, " beta", 0),
    ],
)
def test_backspace_away_from_collapsed_line_start_keeps_native_editing(
    static_repo_server, mode, selection_start, selection_end, expected_value, expected_cursor
):
    with _browser_page(static_repo_server) as page:
        if mode == "structured":
            _install_editor(page, static_repo_server)
            input_selector = "[data-structured-line-input]"
        else:
            _install_freeform_editor(page, static_repo_server, line_count=1)
            input_selector = "[data-freeform-note-input]"
        page.evaluate(
            """({ inputSelector, selectionStart, selectionEnd }) => {
              const input = document.querySelector(inputSelector);
              input.value = 'alpha beta';
              input.focus();
              input.setSelectionRange(selectionStart, selectionEnd);
            }""",
            {
                "inputSelector": input_selector,
                "selectionStart": selection_start,
                "selectionEnd": selection_end,
            },
        )
        page.keyboard.press("Backspace")
        result = page.evaluate(
            """(inputSelector) => {
              const input = document.querySelector(inputSelector);
              return { value: input.value, selection: [input.selectionStart, input.selectionEnd] };
            }""",
            input_selector,
        )

    assert result == {"value": expected_value, "selection": [expected_cursor, expected_cursor]}


def test_enter_expands_active_smart_phrase_without_splitting_note_line(static_repo_server):
    with _browser_page(static_repo_server) as page:
        _install_editor(page, static_repo_server)
        result = page.evaluate(
            """async ({ moduleUrl }) => {
              const { attachSmartPhraseExpander } = await import(moduleUrl);
              let expansions = 0;
              attachSmartPhraseExpander({
                smartPhrases: [{ id: 'phrase-1', trigger: 'HELLO', expansion_text: 'Hello there' }],
                onExpanded: () => { expansions += 1; },
              });
              const row = document.querySelector('[data-structured-statement-row]');
              const input = row.querySelector('[data-structured-line-input]');
              const rowCount = document.querySelectorAll('[data-structured-statement-row]').length;
              input.value = '/hello';
              input.setSelectionRange(6, 6);
              input.dispatchEvent(new Event('input', { bubbles: true }));
              input.dispatchEvent(new KeyboardEvent('keydown', {
                bubbles: true, cancelable: true, key: 'Enter',
              }));
              return {
                expansions,
                rowCountUnchanged: document.querySelectorAll('[data-structured-statement-row]').length === rowCount,
                value: input.value,
              };
            }""",
            {"moduleUrl": f"{static_repo_server}/app/static/js/transcribe/smart-phrases.js"},
        )

    assert result == {"expansions": 1, "rowCountUnchanged": True, "value": "Hello there"}


def test_hydrated_generated_note_starts_copy_review_without_rebuilding_rows(static_repo_server):
    with _browser_page(static_repo_server) as page:
        result = page.evaluate(
            """async ({ moduleUrl }) => {
              const observers = [];
              class ControlledIntersectionObserver {
                constructor(callback) { this.callback = callback; this.targets = new Set(); observers.push(this); }
                observe(target) { this.targets.add(target); }
                unobserve(target) { this.targets.delete(target); }
                disconnect() { this.targets.clear(); }
                trigger(targets = [...this.targets]) {
                  this.callback(targets.map((target) => ({ target, isIntersecting: true })));
                }
              }
              window.IntersectionObserver = ControlledIntersectionObserver;
              document.body.innerHTML = `
                <select data-template><option data-template-mode="freeform" selected>Freeform</option></select>
                <div data-latest data-latest-generated-id="doc-1" data-latest-generated-mode="freeform"></div>
                <div data-structured-panel hidden><div data-structured-sections></div></div>
                <div data-freeform-panel data-generated-freeform-panel><div data-freeform-rows>
                  <article data-freeform-note-row><input type="checkbox" checked data-freeform-note-checkbox><div class="statement-content"><textarea data-freeform-note-input>First line</textarea></div></article>
                  <article data-freeform-note-row><input type="checkbox" checked data-freeform-note-checkbox><div class="statement-content"><textarea data-freeform-note-input>Second line</textarea></div></article>
                </div></div>
                <button data-copy-all></button><div data-toolbar></div><div data-status></div><div data-badge></div>`;
              const dom = {
                generateOutputTemplateSelect: document.querySelector('[data-template]'),
                generatedStructuredPanel: document.querySelector('[data-structured-panel]'),
                generatedStructuredSections: document.querySelector('[data-structured-sections]'),
                generatedFreeformPanel: document.querySelector('[data-freeform-panel]'),
                generatedFreeformRows: document.querySelector('[data-freeform-rows]'),
                copyStructuredLinesButton: document.querySelector('[data-copy-all]'),
                latestGeneratedOutput: document.querySelector('[data-latest]'),
                noteEditorToolbar: document.querySelector('[data-toolbar]'),
                structuredCopyStatus: document.querySelector('[data-status]'),
                templateModeBadge: document.querySelector('[data-badge]'),
              };
              const originalRows = [...dom.generatedFreeformRows.children];
              const finalRow = originalRows.at(-1);
              let finalRowBottom = 1000;
              dom.generatedFreeformPanel.getBoundingClientRect = () => ({
                bottom: 1000, height: 1000, left: 0, right: 500, top: 0, width: 500,
              });
              finalRow.getBoundingClientRect = () => ({
                bottom: finalRowBottom,
                height: 40,
                left: 0,
                right: 500,
                top: finalRowBottom - 40,
                width: 500,
              });
              finalRow.getClientRects = () => [finalRow.getBoundingClientRect()];
              const { createStructuredEditor } = await import(moduleUrl);
              const editor = createStructuredEditor({
                dom,
                structuredSectionDefinitions: [],
                getTranscriptId: () => 'transcript-1',
                getDraftText: () => '',
                getTranscriptWaitingForText: () => false,
                syncGenerationAvailability: () => {},
                onNoteEditorChanged: () => {},
              });
              editor.bootstrapFromDom();
              editor.initializeHydratedGeneratedDocument({
                id: 'doc-1', kind: 'generated_note', status: 'ready', document_mode: 'freeform',
                edited_output_text: 'First line\\nSecond line',
              });
              await new Promise((resolve) => requestAnimationFrame(resolve));
              await new Promise((resolve) => requestAnimationFrame(resolve));
              const panel = dom.generatedFreeformPanel;
              const beforeReview = editor.noteCopyReviewBlocker();
              panel.getBoundingClientRect = () => ({ bottom: 100, height: 100, left: 0, right: 500, top: 0, width: 500 });
              finalRowBottom = 100;
              const copyObserver = observers.find((observer) => observer.targets.has(panel));
              copyObserver.trigger([panel]);
              const afterReview = editor.noteCopyReviewBlocker();

              editor.initializeHydratedGeneratedDocument({
                id: 'working:transcript-1', kind: 'working_note', status: 'ready', document_mode: 'freeform',
              });
              return {
                beforeReview,
                afterReview,
                preservedRows: originalRows.every((row, index) => dom.generatedFreeformRows.children[index] === row),
                workingNoteBlocker: editor.noteCopyReviewBlocker(),
              };
            }""",
            {"moduleUrl": f"{static_repo_server}/app/static/js/transcribe/structured.js"},
        )

    assert "Scroll to the bottom" in result["beforeReview"]
    assert result["afterReview"] is None
    assert result["preservedRows"] is True
    assert result["workingNoteBlocker"] is None
