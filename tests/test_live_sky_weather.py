from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
UI=(ROOT/'ui_design.py').read_text(); APP=(ROOT/'app.py').read_text()
def test_open_meteo_real_fields_and_cache():
 assert 'api.open-meteo.com/v1/forecast' in UI
 assert 'temperature_2m,weather_code,is_day' in UI and 'daily=sunrise,sunset' in UI
 assert '1800000' in UI and 'timezone=auto' in UI
def test_location_only_on_click_and_manual_city():
 assert 'data-locate' in UI and 'getCurrentPosition' in UI and 'Riyadh' in UI
 assert 'geolocation=(self)' in APP
def test_sun_moon_day_night_and_reduced_motion():
 for x in ['pd-sun','pd-moon','pd-stars','data-sky="night"','prefers-reduced-motion']: assert x in UI
def test_motion_under_400ms():
 assert '--pd-dur-slow:380ms' in UI and 'duration=360' in UI and '560ms' not in UI
def test_prices_unchanged():
 t=(ROOT/'tenancy.py').read_text(); assert '"price_monthly_sar": 149' in t and '"price_monthly_sar": 349' in t and '"price_monthly_sar": 799' in t
