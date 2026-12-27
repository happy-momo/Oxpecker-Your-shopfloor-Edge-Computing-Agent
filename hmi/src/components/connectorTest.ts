import type { ConnectorTestResult } from '../api'
import { apiMsg, safeApiErrorParams, type ApiErrorParams } from '../i18n/apiMsg'

function uniqueIssues(issues: Array<string | undefined>): string[] {
  return [...new Set(issues.map((issue) => issue?.trim()).filter((issue): issue is string => Boolean(issue)))]
}

/** Localize a diagnostic by its stable issue code (same-index arrays from the
 *  backend); uncoded legacy text passes through unchanged. */
function localizeIssue(
  text: string, codes?: string[], params?: ApiErrorParams[], index = 0,
): string {
  const code = codes?.[index]
  if (!code) return text
  return apiMsg(Object.assign(new Error(text), { code }),
    safeApiErrorParams(params?.[index]))
}

/** Keep the summary and per-run diagnostics in one complete, de-duplicated result. */
export function normalizeConnectorTestResult(result: ConnectorTestResult): ConnectorTestResult {
  const runs = result.runs.map((run) => {
    const message = run.code && run.error
      ? apiMsg(Object.assign(new Error(run.error), { code: run.code }),
        safeApiErrorParams(run.error_params))
      : run.error
        ? localizeIssue(run.error, run.issue_code ? [run.issue_code] : undefined,
          run.issue_code && run.issue_params && !Array.isArray(run.issue_params)
            ? [run.issue_params] : undefined)
        : run.error
    const localizedIssues = (run.issues || []).map((text, index) =>
      localizeIssue(text, run.issue_codes,
        Array.isArray(run.issue_params) ? run.issue_params : undefined, index))
    return { ...run, error: message, issues: uniqueIssues([...localizedIssues, message]) }
  })
  // summary issues carry their own code/params arrays; a coded run error is
  // duplicated at top level and dropped here (the run carries the localized copy)
  const summaryIssues = result.issues
    .map((text, index) => ({ text, index }))
    .filter(({ text }) => !result.runs.some((run) => run.code && run.error === text))
    .map(({ text, index }) =>
      localizeIssue(text, result.issue_codes, result.issue_params, index))
  return {
    ...result,
    runs,
    issues: uniqueIssues([
      ...summaryIssues,
      ...runs.flatMap((run) => [...(run.issues || []), run.error]),
    ]),
    sample_preview: [...result.sample_preview],
  }
}

/** Transport and validation failures use the same visible result contract as HTTP 200 failures. */
export function failedConnectorTest(message: string): ConnectorTestResult {
  return {
    ok: false,
    runs: [],
    total_samples: 0,
    issues: uniqueIssues([message]),
    sample_preview: [],
  }
}
