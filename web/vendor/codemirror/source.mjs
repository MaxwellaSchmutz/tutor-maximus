// Bundled into editor.js. Rebuild command and package versions: README.txt.
import {basicSetup} from "codemirror";
import {EditorView, keymap, lineNumbers} from "@codemirror/view";
import {EditorState} from "@codemirror/state";
import {indentWithTab} from "@codemirror/commands";
import {indentUnit} from "@codemirror/language";
import {autocompletion} from "@codemirror/autocomplete";
import {python, localCompletionSource, globalCompletion} from "@codemirror/lang-python";
import {oneDark} from "@codemirror/theme-one-dark";

const look = [python(), indentUnit.of("    "), EditorState.tabSize.of(4), oneDark];

// Built-in names only. The stock list also inserts whole def/for/class headers, and that syntax is graded.
function builtins(context) {
  const found = globalCompletion(context);
  return found && {...found, options: found.options.filter(o => !o.apply && o.type !== "keyword")};
}

// Puts an editor over a textarea, which stays the form field and gets an input event on every edit.
export function attach(textarea, {label, onCursor, onFormat}) {
  const extensions = [
    keymap.of([{key: "Shift-Alt-f", run: () => { onFormat(true); return true; }}, indentWithTab]),
    basicSetup, look,
    autocompletion({override: [localCompletionSource, builtins]}),
    EditorView.contentAttributes.of({"aria-label": label}),
    EditorView.domEventHandlers({blur: () => { onFormat(false); }}),
  ];
  const view = new EditorView({
    state: EditorState.create({doc: textarea.value, extensions}),
    dispatchTransactions(trs, view) {
      view.update(trs);
      if (trs.some(tr => tr.docChanged)) {
        textarea.value = view.state.doc.toString();
        textarea.dispatchEvent(new Event("input", {bubbles: true}));
      }
      cursor(view);
    },
  });
  function cursor(view) {
    const head = view.state.selection.main.head, line = view.state.doc.lineAt(head);
    onCursor(line.number, head - line.from + 1);
  }
  textarea.hidden = true;
  textarea.after(view.dom);
  cursor(view);
  return {
    // Another exercise's text: not typing, and not undoable into the previous one.
    load(text) {
      textarea.value = text;
      view.setState(EditorState.create({doc: text, extensions}));
      cursor(view);
    },
    // Changes only the part that differs, so the cursor and undo history survive.
    replace(text) {
      const old = view.state.doc.toString();
      if (old === text) return;
      const most = Math.min(old.length, text.length);
      let from = 0, end = 0;
      while (from < most && old[from] === text[from]) from++;
      while (end < most - from && old[old.length - 1 - end] === text[text.length - 1 - end]) end++;
      view.dispatch({changes: {from, to: old.length - end, insert: text.slice(from, text.length - end)}});
    },
    focus: () => view.focus(),
  };
}

// A read-only listing of earlier code.
export function show(parent, text) {
  new EditorView({parent, state: EditorState.create({doc: text, extensions: [
    lineNumbers(), look, EditorState.readOnly.of(true), EditorView.editable.of(false)]})});
}
