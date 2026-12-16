<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { autocompletion, type Completion } from "@codemirror/autocomplete";
import { setDiagnostics } from "@codemirror/lint";
import { EditorState, StateEffect, StateField, type Extension } from "@codemirror/state";
import { EditorView, Decoration } from "@codemirror/view";
import { basicSetup } from "codemirror";

type Choice = { label: string; detail: string; kind: "field" | "factor" | "operator" | "number" };
const props = defineProps<{
  modelValue: string;
  fields: Record<string, string>;
  factors: Record<string, string>;
  operators: Record<string, string>;
  signatures?: Record<string, string[]>;
  readonly?: boolean;
  error?: { message: string; start: number; end: number } | null;
}>();
const emit = defineEmits<{ "update:modelValue": [value: string] }>();
const host = ref<HTMLElement>();
let view: EditorView | undefined;

const choices = computed<Choice[]>(() => [
  ...Object.entries(props.fields).map(([label, detail]) => ({ label, detail, kind: "field" as const })),
  ...Object.entries(props.factors).map(([label, detail]) => ({ label, detail, kind: "factor" as const })),
  ...Object.entries(props.operators).map(([label, detail]) => ({ label, detail, kind: "operator" as const })),
]);
const operators = computed(() => new Set(Object.keys(props.operators).map((x) => x.toUpperCase())));

const refreshInvalid = StateEffect.define<null>();
const invalidField = StateField.define({
  create: (state) => tokenDecorations(state.doc.toString()),
  update: (value, transaction) => transaction.docChanged || transaction.effects.some((effect) => effect.is(refreshInvalid)) ? tokenDecorations(transaction.newDoc.toString()) : value,
  provide: (field) => EditorView.decorations.from(field),
});
function tokenDecorations(source: string) {
  const ranges = [];
  const pattern = /(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?|[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?|[^\s]/g;
  for (const match of source.matchAll(pattern)) {
    const token = match[0];
    const kind = /^\d|^\.\d/.test(token) ? "number"
      : operators.value.has(token.toUpperCase()) ? "operator"
      : Object.hasOwn(props.fields, token) || token.startsWith("field_") && Object.hasOwn(props.factors, token) ? "field"
      : Object.hasOwn(props.factors, token) ? "factor"
      : /^[()+\-*/,.]$/.test(token) ? "punctuation" : "invalid-token";
    ranges.push(Decoration.mark({ class: `cm-formula-${kind}` }).range(match.index!, match.index! + token.length));
  }
  return Decoration.set(ranges, true);
}

const completionSource = (context: import("@codemirror/autocomplete").CompletionContext) => {
  const word = context.matchBefore(/[\w.]*/);
  if (!word || (!word.text && !context.explicit)) return null;
  const options: Completion[] = choices.value.map((item) => ({
    label: item.label,
    detail: item.detail,
    type: item.kind === "field" ? "variable" : item.kind,
    boost: item.kind === "factor" ? 2 : 0,
    info: item.kind === "operator" ? `${item.label}(${(props.signatures?.[item.label.toLowerCase()] ?? ["x"]).join(", ")})` : item.detail,
  }));
  return { from: word.from, options, validFor: /^[\w.]*$/ };
};
const theme = EditorView.theme({
  "&": { border: "1px solid #d8e3e4", borderRadius: "8px", backgroundColor: "#f6faf9", color: "#183732", fontSize: "15px" },
  "&.cm-focused": { outline: "2px solid #9fd6c6" },
  ".cm-scroller": { fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace", lineHeight: "1.7", overflow: "auto" },
  ".cm-content": { padding: "10px 12px", minHeight: "76px", caretColor: "#183732" },
  ".cm-gutters": { display: "none" },
  ".cm-tooltip-autocomplete": { fontFamily: "system-ui, sans-serif", borderRadius: "8px", boxShadow: "0 6px 24px #2036302b" },
  ".cm-completionDetail": { marginLeft: "12px", color: "#74838d" },
  ".cm-formula-number": { color: "#a45b16", fontWeight: "600" },
  ".cm-formula-field": { color: "#08775f", fontWeight: "600" },
  ".cm-formula-factor": { color: "#236ac1", fontWeight: "600" },
  ".cm-formula-operator": { color: "#7946ac", fontWeight: "600" },
  ".cm-formula-punctuation": { color: "#52636f" },
  ".cm-formula-invalid-token": { textDecoration: "underline wavy #c53f37 1.5px", textUnderlineOffset: "3px" },
  ".cm-lintRange-error": { textDecoration: "underline wavy #c53f37 1.5px", textUnderlineOffset: "3px", backgroundImage: "none" },
  ".cm-tooltip-lint": { fontFamily: "system-ui, sans-serif" },
});
function syncDiagnostics() {
  if (!view) return;
  const diagnostics = props.error ? [{
    from: Math.max(0, Math.min(props.error.start, Math.max(0, view.state.doc.length - 1))),
    to: Math.max(0, Math.min(Math.max(props.error.end, props.error.start + 1), view.state.doc.length)),
    severity: "error" as const,
    message: props.error.message,
  }] : [];
  view.dispatch(setDiagnostics(view.state, diagnostics));
}
function insertToken(token: string) {
  if (!view) return;
  const { from, to } = view.state.selection.main;
  let text = token;
  if (Object.hasOwn(props.operators, token)) {
    const id = token.toLowerCase();
    const param = view.state.doc.sliceString(from, to) || "close";
    const params = props.signatures?.[id] ?? ["x"];
    const args = params.map((p, i) => p === "n" ? "20" : i === 0 ? param : "volume").join(", ");
    text = `${token}(${args})`;
  }
  view.dispatch({ changes: { from, to, insert: text }, selection: { anchor: from + text.length }, scrollIntoView: true });
  view.focus();
}
defineExpose({ insertToken });
onMounted(() => {
  if (!host.value) return;
  const extensions: Extension[] = [
    basicSetup,
    EditorState.readOnly.of(!!props.readonly),
    EditorView.editable.of(!props.readonly),
    invalidField,
    autocompletion({ override: [completionSource], activateOnTyping: true, defaultKeymap: true }),
    theme,
    EditorView.updateListener.of((update) => {
      if (update.docChanged) emit("update:modelValue", update.state.doc.toString());
    }),
    EditorView.lineWrapping,
  ];
  view = new EditorView({
    parent: host.value,
    state: EditorState.create({ doc: props.modelValue, extensions }),
  });
  syncDiagnostics();
});
watch(() => props.modelValue, (value) => {
  if (!view || view.state.doc.toString() === value) return;
  view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: value } });
});
watch(() => props.error, syncDiagnostics, { deep: true });
watch(choices, () => {
  if (!view) return;
  view.dispatch({ effects: refreshInvalid.of(null) });
});
onBeforeUnmount(() => view?.destroy());
</script>

<template><div ref="host" class="formula-editor" /></template>

<style>
.formula-editor .cm-editor { width: 100%; }
.formula-editor .cm-tooltip-lint { padding: 7px 10px; border-radius: 6px; }
</style>
