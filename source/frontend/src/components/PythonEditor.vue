<script setup lang="ts">
import { onMounted, onBeforeUnmount, ref, watch } from "vue";
import { basicSetup, EditorView } from "codemirror";
import { EditorState } from "@codemirror/state";
import { python } from "@codemirror/lang-python";
import { syntaxTree, indentUnit } from "@codemirror/language";
import { linter, lintGutter, type Diagnostic } from "@codemirror/lint";
import { autocompletion, completeFromList } from "@codemirror/autocomplete";
const props = defineProps<{
  modelValue: string;
  readonly: boolean;
  numpy: Record<string, number>;
  operators: Record<string, string>;
  factors?: Record<string, string>;
  benchmarks?: Record<string, string>;
}>();
const emit = defineEmits<{ "update:modelValue": [value: string] }>();
const host = ref<HTMLElement>(),
  issue = ref("");
let editor: EditorView | undefined;
const lint = linter(
  (view) => {
    const errors: Diagnostic[] = [];
    syntaxTree(view.state).iterate({
      enter(node) {
        if (node.type.isError) {
          const line = view.state.doc.lineAt(node.from);
          errors.push({
            from: node.from,
            to: node.to,
            severity: "error",
            message:
              "第 " + line.number + " 行语法错误，请检查括号、冒号和缩进",
          });
        }
      },
    });
    issue.value = errors[0]?.message ?? "";
    return errors;
  },
  { delay: 300 },
);
onMounted(() => {
  editor = new EditorView({
    parent: host.value,
    doc: props.modelValue,
    extensions: [
      basicSetup,
      python(),
      indentUnit.of("    "),
      EditorState.readOnly.of(props.readonly),
      EditorView.editable.of(!props.readonly),
      EditorView.contentAttributes.of({
        "aria-label": "Python 源码",
        spellcheck: "false",
      }),
      autocompletion({
        override: [
          (context) => {
            const prefix = context.matchBefore(/\bnp\.\w*/);
            if (prefix)
              return {
                from: prefix.from + 3,
                options: Object.entries(props.numpy).map(([name, count]) => ({
                  label: name.slice(3),
                  type: "function",
                  detail:
                    name === "np.clip"
                      ? "(x, min, max)"
                      : count === 1
                        ? "(x)"
                        : "(x, y)",
                })),
              };
            const apiOptions = [
              ...["ctx.date", "ctx.is_rebalance_day", "ctx.universe", "ctx.positions", "ctx.cash_weight", "ctx.equity"].map((label) => ({ label, type: "property", boost: 15 })),
              ...["factor", "factor_history", "price", "market_cap", "industry", "benchmark", "benchmark_ma", "select_top", "log"].map((name) => ({ label: "ctx." + name, type: "function", detail: name === "factor" ? "(key, *, winsorize=None, neutralize=None, standardize=None, industry_scheme='sw2021')" : undefined, boost: 12 })),
              ...Object.entries(props.factors ?? {}).map(([key, name]) => ({ label: key, type: "constant", detail: name })),
              ...Object.entries(props.benchmarks ?? {}).map(([key, name]) => ({ label: key, type: "constant", detail: name })),
            ];
            return completeFromList([
              ...apiOptions,
              { label: "np", type: "namespace" },
              ...["def", "return"].map((label) => ({
                label,
                type: "keyword",
                boost: 20,
              })),
              ...Object.entries(props.operators).map(([label, detail]) => ({
                label,
                detail,
                type: "function",
                boost: 10,
              })),
            ])(context);
          },
        ],
      }),
      ...(props.readonly ? [] : [lint, lintGutter()]),
      EditorView.updateListener.of((update) => {
        if (update.docChanged)
          emit("update:modelValue", update.state.doc.toString());
      }),
    ],
  });
});
watch(
  () => props.modelValue,
  (value) => {
    if (editor && editor.state.doc.toString() !== value)
      editor.dispatch({
        changes: { from: 0, to: editor.state.doc.length, insert: value },
      });
  },
);
onBeforeUnmount(() => editor?.destroy());
</script>
<template>
  <div class="python">
    <div ref="host"></div>
    <div v-if="!readonly" class="hint" role="status" :class="{ error: issue }">
      {{ issue || "Ctrl + Space 显示补全建议" }}
    </div>
  </div>
</template>
<style scoped>
.python {
  border: 1px solid #d6e2df;
  border-radius: 10px;
  margin-top: 7px;
  overflow: hidden;
  background: #fbfdfc;
}
.python:focus-within {
  border-color: #16866d;
}
.python :deep(.cm-editor) {
  font-size: 14px;
  outline: none;
}
.python :deep(.cm-scroller) {
  font-family: ui-monospace, monospace;
  line-height: 1.65;
  min-height: 164px;
  max-height: 38vh;
}
.python :deep(.cm-gutters) {
  background: #f2f7f5;
  color: #879994;
  border-color: #dbe7e4;
}
.python :deep(.cm-activeLine),
.python :deep(.cm-activeLineGutter) {
  background: #e9f5ef;
}
.hint {
  font-size: 12px;
  color: #677e79;
  padding: 7px 12px;
  border-top: 1px solid #e0eae6;
}
.hint.error {
  color: #aa3737;
  background: #fff5f4;
}
</style>
