/** Whether the browser can mask a text field (`-webkit-text-security`: Chrome, Edge, Safari, Firefox 114 and later,
 *  per MDN's compatibility data). Where it cannot, the key field falls back to `type="password"`, which may offer to
 *  save the key as a password but never shows it. A password field is what browsers treat as a login form; a masked
 *  text field is not. */
export function canMaskText(): boolean {
  return typeof CSS !== 'undefined' && typeof CSS.supports === 'function' && CSS.supports('-webkit-text-security', 'disc')
}
