(() => {
  'use strict';

  const registry = document.getElementById('worker-registry');
  const status = document.getElementById('registry-state');
  const refresh = document.getElementById('refresh-workers');
  const presence = {online: 'Online', stale: 'Sygnał nieświeży', offline: 'Offline', unknown: 'Brak sygnału'};
  const credentials = {active: 'Aktywne', expired: 'Wygasłe', revoked: 'Cofnięte'};
  const safety = {running: 'Zadanie w toku', idle_confirmed: 'Potwierdzona bezczynność'};
  const dateFormat = new Intl.DateTimeFormat('pl-PL', {dateStyle: 'short', timeStyle: 'medium'});
  const formatTime = value => Number.isFinite(value) ? dateFormat.format(value * 1000) : 'Brak danych';

  function workerCard(worker) {
    const card = document.createElement('li');
    const heading = document.createElement('h3');
    heading.textContent = worker.worker_id;
    const details = document.createElement('dl');
    const capability = worker.capability;
    const fields = [
      ['Obecność (heartbeat)', presence[worker.presence] ?? 'Brak danych'],
      ['Ostatni sygnał', formatTime(worker.heartbeat_at)],
      ['Poświadczenia', credentials[worker.credential_status] ?? 'Brak danych'],
      ['Stan koordynatora', safety[worker.durable_state] ?? 'Nieznany'],
      ['Aktywny przydział', worker.assignment?.job_id ?? 'Brak potwierdzonego przydziału'],
      ['Zgłoszony alias modelu', capability
        ? capability.reported_model_sha256 + (capability.fresh ? '' : ' (nieświeży)')
        : 'Brak danych'],
      ['Wersja i aktualizacja', 'Brak danych'],
      ['Zasoby i telemetria', 'Brak danych'],
    ];
    for (const [label, value] of fields) {
      const row = document.createElement('div');
      const term = document.createElement('dt');
      const description = document.createElement('dd');
      term.textContent = label;
      description.textContent = value;
      row.append(term, description);
      details.append(row);
    }
    card.append(heading, details);
    return card;
  }

  let loading = false;
  async function loadRegistry() {
    if (loading) return;
    loading = true;
    refresh.setAttribute('aria-disabled', 'true');
    status.textContent = 'Odczytuję rejestr…';
    try {
      const response = await fetch('/api/remote-workers/registry', {
        credentials: 'same-origin',
        cache: 'no-store',
      });
      if (!response.ok) throw new Error(String(response.status));
      const data = await response.json();
      registry.replaceChildren(...data.workers.map(workerCard));
      status.textContent = data.workers.length
        ? `Urządzenia: ${data.workers.length}. Stan na ${formatTime(data.observed_at)}.`
        : 'Brak zarejestrowanych urządzeń.';
    } catch (error) {
      registry.replaceChildren();
      status.textContent = error.message === '401'
        ? 'Sesja wygasła. Wróć do panelu i zaloguj się ponownie.'
        : 'Nie udało się odczytać rejestru. Spróbuj odświeżyć.';
    } finally {
      loading = false;
      refresh.removeAttribute('aria-disabled');
    }
  }

  refresh.addEventListener('click', loadRegistry);
  loadRegistry();
})();
