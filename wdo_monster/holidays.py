from datetime import date

import httpx

from .models import Settings


def collect_holidays(settings: Settings, first_year: int, last_year: int) -> Settings:
    if not 1900 <= first_year <= last_year <= 2199:
        raise ValueError("A Brasil API fornece feriados apenas entre 1900 e 2199")
    holidays = set(settings.holidays)
    with httpx.Client(timeout=5) as client:
        for year in range(first_year, last_year + 1):
            try:
                response = client.get(f"https://brasilapi.com.br/api/feriados/v1/{year}")
                response.raise_for_status()
                rows = response.json()
                if not isinstance(rows, list) or not rows:
                    raise ValueError("Lista de feriados ausente")
                dates = {date.fromisoformat(row["date"]) for row in rows}
                if any(day.year != year for day in dates):
                    raise ValueError("Feriado fora do ano solicitado")
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                raise RuntimeError(f"Não foi possível coletar feriados de {year} na Brasil API") from exc
            holidays.update(dates)
    # Preserve previously configured closures that the national calendar does not cover.
    return settings.model_copy(update={"holidays": sorted(holidays)})
