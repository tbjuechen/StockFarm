import type { LibraryDocument } from "./factors";

/** Validate the preview shape. The server validates formulas and all schema limits. */
export function parseLibrary(text: string): LibraryDocument {
  const value = JSON.parse(text);
  const object = (item: unknown): item is Record<string, unknown> =>
    typeof item === "object" && item !== null && !Array.isArray(item);
  const labels = (item: unknown) => object(item) && Object.values(item).every(v => typeof v === "string");
  const entries = (items: unknown) => Array.isArray(items) && items.every(item =>
    object(item) && [item.key, item.name, item.formula].every(v => typeof v === "string"));
  if (!object(value) || value.schema_version !== 1 || !entries(value.factors) ||
      !entries(value.derived_fields) || !Array.isArray(value.operators) ||
      !value.operators.every(item => object(item) && typeof item.key === "string") ||
      !labels(value.factor_sources) || !labels(value.operator_sources)) {
    throw new Error("因子库 JSON 结构或版本无效，请参考默认 JSON");
  }
  return value as unknown as LibraryDocument;
}
