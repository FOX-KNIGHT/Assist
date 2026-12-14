/** Joins truthy class names. Kept out of the component files so those export
 *  components only, which is what oxlint's react/only-export-components wants. */
export function cx(...parts: Array<string | false | null | undefined>): string {
  return parts.filter(Boolean).join(' ');
}
