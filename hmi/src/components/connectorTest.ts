import type { ConnectorTestResult } from '../api'
import { apiMsg, safeApiErrorParams } from '../i18n/apiMsg'

function uniqueIssues(issues: Array<string | undefined>): string[] {
  return [...new Set(issues.map((issue) => issue?.trim()).filter((issue): issue is string => Boolean(issue)))]
}

/** Keep the summary and per-run diagnostics in one complete, de-duplicated result. */
export function normalizeConnectorTestResult(result: ConnectorTestResult): ConnectorTestResult {
  const runs = result.runs.map((run) => {
    const message = run.code && run.error
      ? apiMsg(Object.assign(new Error(run.error), { code: run.code }),
        safeApiErrorParams(run.error_params)) : run.error
    return { ...run, error: message, issues: uniqueIssues([...(run.issues || []), message]) }
  })
  return {
    ...result,
    runs,
    issues: uniqueIssues([
      // A coded top-level message is duplicated in its run, which carries the
      // validated interpolation data. Older uncoded issues remain unchanged.
      ...result.issues.filter((issue) => !result.runs.some((run) => run.code && run.error === issue)),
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
