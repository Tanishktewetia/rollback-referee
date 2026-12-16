"""Pick the Run Admin adapter: Cloud Run Admin v2, the simulated region, or the fake.

``RUN_ADMIN=fake`` gives each incident its own fake service, seeded from the incident's
fixture bundle the first time the executor touches it and saved under
``FAKE_RUN_ADMIN_STATE`` (a directory) so an executor restart can still reconcile.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from rr_common.settings import Settings
from rr_db.models import Incident, Service
from rr_db.repositories import service_ref
from rr_domain.ports import Clock, RunAdminPort
from rr_telemetry.fake_run_admin import FakeRunAdmin
from rr_telemetry.fixtures import load_bundle


@lru_cache(maxsize=1)
def _gcp() -> RunAdminPort:
    from rr_telemetry.run_admin import GcpRunAdmin

    return GcpRunAdmin()


@lru_cache(maxsize=4)
def _sim(base_url: str) -> RunAdminPort:
    from rr_telemetry.sim import SimRunAdmin

    return SimRunAdmin(base_url)


class RunAdminFactory:
    def __init__(self, settings: Settings, clock: Clock):
        self.settings = settings
        self.clock = clock
        self._fakes: dict[str, FakeRunAdmin] = {}

    def __call__(self, incident: Incident, service: Service) -> RunAdminPort:
        if self.settings.run_admin == "gcp":
            return _gcp()
        if self.settings.run_admin == "sim":
            return _sim(self.settings.sim_url)
        return self.fake_for(incident, service)

    def fake_for(self, incident: Incident, service: Service) -> FakeRunAdmin:
        key = str(incident.id)
        if key in self._fakes:
            return self._fakes[key]
        state_file = None
        if self.settings.fake_run_admin_state:
            folder = Path(self.settings.fake_run_admin_state)
            folder.mkdir(parents=True, exist_ok=True)
            state_file = folder / f"{key}.json"
        fake = FakeRunAdmin(self.clock, state_file)
        ref = service_ref(service)
        if not fake.has(ref) and incident.telemetry_source:
            bundle = load_bundle(self.settings.fixtures_dir, incident.telemetry_source)
            fake.seed_from_bundle(ref, bundle, incident.opened_at)
        self._fakes[key] = fake
        return fake
