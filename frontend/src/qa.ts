interface QAStatus {
  mode: string;
  declared_revision: string;
  frontend_index_sha256: string | null;
  fixture: string;
  scenarios: string[];
  transport_mode: string;
  runtime_instance_id: string;
  process_counters: { mock_dispatches: number; rejected_requests: number };
  historical_dispatch_totals: null;
  data_isolation: string;
  seeded_session: { session_id: string; round_id: string; seeded: boolean };
}

// This panel is present only when the dedicated local QA backend exposes its API.
export async function initializeQA(): Promise<void> {
  try {
    const response = await fetch('/api/qa/status', { cache: 'no-store' });
    if (!response.ok) return;
    const panel = document.createElement('section');
    const heading = document.createElement('h2');
    heading.textContent = 'Synthetic QA · MOCK';
    const detail = document.createElement('pre');
    const select = document.createElement('select');
    select.setAttribute('aria-label', 'Native Decision mock scenario');
    const refresh = document.createElement('button');
    refresh.type = 'button';
    refresh.textContent = 'Refresh QA evidence';
    panel.append(heading, select, refresh, detail);
    document.body.prepend(panel);
    const render = (status: QAStatus) => {
      select.replaceChildren(...status.scenarios.map(name => new Option(name, name)));
      select.value = status.fixture;
      detail.textContent = JSON.stringify(status, null, 2);
    };
    render(await response.json() as QAStatus);
    refresh.onclick = async () => {
      const next = await fetch('/api/qa/status', { cache: 'no-store' });
      if (next.ok) render(await next.json() as QAStatus);
      else detail.textContent = 'Unable to read QA evidence.';
    };
    select.onchange = async () => {
      const changed = await fetch('/api/qa/scenario', { method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ scenario: select.value }) });
      if (!changed.ok) detail.textContent = 'Unable to select QA scenario.';
      else refresh.click();
    };
  } catch {
    // The normal production application does not expose the QA endpoint.
  }
}
