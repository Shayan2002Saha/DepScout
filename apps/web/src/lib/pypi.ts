// The same rules the App API applies to a run request (depscout_core.models), checked in the browser
// first so mistakes show next to the field. The App API still decides.

export const MAX_NAME = 200;
export const MAX_VERSION = 100;
export const MAX_QUESTION = 2000;

const NAME = /^([A-Z0-9]|[A-Z0-9][A-Z0-9._-]*[A-Z0-9])$/i;

// PEP 440's version pattern (the spec's appendix, as `packaging` uses it).
const VERSION = new RegExp(
  "^v?(?:(?:[0-9]+!)?[0-9]+(?:\\.[0-9]+)*" +
    "(?:[-_.]?(?:a|b|c|rc|alpha|beta|pre|preview)[-_.]?[0-9]*)?" +
    "(?:-[0-9]+|[-_.]?(?:post|rev|r)[-_.]?[0-9]*)?" +
    "(?:[-_.]?dev[-_.]?[0-9]*)?)" +
    "(?:\\+[a-z0-9]+(?:[-_.][a-z0-9]+)*)?$",
  "i",
);

/** Why a package name can't be used, or null if it can. */
export function nameProblem(name: string): string | null {
  const value = name.trim();
  if (!value) return "Enter the name of a PyPI package.";
  if (value.length > MAX_NAME) return `A package name has at most ${MAX_NAME} characters.`;
  if (!NAME.test(value)) {
    return "Not a valid PyPI name: letters, digits, '.', '_' and '-' only, starting and ending with a letter or digit.";
  }
  return null;
}

/** Why a version can't be used, or null if it can (empty: the latest release). */
export function versionProblem(version: string): string | null {
  const value = version.trim();
  if (!value) return null;
  if (value.length > MAX_VERSION) return `A version has at most ${MAX_VERSION} characters.`;
  if (!VERSION.test(value)) return "Not a valid version (PEP 440), for example 2.32.3 or 1.0rc1.";
  return null;
}
