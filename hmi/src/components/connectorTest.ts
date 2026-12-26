import type { ConnectorTestResult } from '../api'

function uniqueIssues(issues: Array<string | undefined>): string[] {
  return [...new Set(issues.map((issue) => issue?.trim()).filter((issue): issue is string => Boolean(issue)))]
}

/** Keep the summary and per-run diagnostics in one complete, de-duplicated result. */
export function normalizeConnectorTestResult(result: ConnectorTestResult): ConnectorTestResult {
  const runs = result.runs.map((run) => ({
    ...run,
    issues: uniqueIssues([...(run.issues || []), run.error]),
  }))
  return {
    ...result,
    runs,
    issues: uniqueIssues([
      ...result.issues,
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
