"""
HorsePlus API Client
Adapted from the original horseplus_api.py — no file I/O, credentials passed as parameters.
"""
import logging
import requests
from typing import Optional, Dict, Any, List
from datetime import datetime, timedelta, timezone

_LOGGER = logging.getLogger(__name__)

BASE_URL = "https://my.horseplus.app"
# X-APP-VERSION from the public web app bundle (my.horseplus.app, 2026-11-30).
APP_VERSION = "84feabfdc27d8546ff0ac546cc51549836d3057b"


class HorsePlusAPI:
    """Thread-safe HorsePlus API client with automatic session renewal."""

    def __init__(self, email: str, password: str):
        self.email = email
        self.password = password
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "Mozilla/5.0 (Linux; Android 6.0; Nexus 5 Build/MRA58N) AppleWebKit/537.36",
            "Accept": "application/json;charset=utf-8",
            "Content-Type": "application/json;charset=UTF-8",
            "x-app-version": APP_VERSION,
            "Origin": BASE_URL,
        })
        self.user_data: Optional[Dict[str, Any]] = None
        self._reauth_in_progress = False

    # ── Authentication ──────────────────────────────────────────────────────────

    def login(self) -> Dict[str, Any]:
        """Authenticate and return full user data."""
        endpoint = f"{BASE_URL}/api/unauthorized/application/authentication/login"
        payload = {"emailAddress": self.email, "password": self.password}

        old_headers = dict(self.session.headers)
        self.session = requests.Session()
        self.session.headers.update(old_headers)

        _LOGGER.info("Logging in as %s ...", self.email)
        response = self.session.post(endpoint, json=payload)
        response.raise_for_status()

        data = response.json()
        self.user_data = self._user_from_login(data)

        if "Authorization" in response.headers:
            self.session.headers["Authorization"] = response.headers["Authorization"]

        _LOGGER.info(
            "Login successful — %s %s @ %s",
            self.user_data.get("name", {}).get("firstName"),
            self.user_data.get("name", {}).get("lastName"),
            self.user_data.get("farm", {}).get("name"),
        )
        return data

    @staticmethod
    def _user_from_login(data: Any) -> Dict[str, Any]:
        """Map legacy and current login payloads onto the fields this client reads.

        The web app shipped 2026-11-30 (bundle index-CugGSScU.js) no longer
        returns a top-level user with an ``id`` key. It returns::

            {"authentication": {
                "user": {"userId", "personId", "displayName", ...},
                "selectedFarm": {"farmId", "facilities", "alias", ...},
                "availableHorses": {"own": [...], "shared": [...]}
            }}

        Older responses used ``user.id``, ``user.farm.id``, and a sibling
        ``person.id``. Reading either shape with ``["id"]`` is what surfaced
        as Telegram ``'id'`` (KeyError) during automatic booking.
        """
        if not isinstance(data, dict):
            return {}

        auth = data.get("authentication")
        if not isinstance(auth, dict):
            auth = data

        source = auth.get("user") if isinstance(auth.get("user"), dict) else None
        if source is None and isinstance(data.get("user"), dict):
            source = data["user"]
        user = dict(source or {})

        user_id = user.get("id") or user.get("userId")
        if user_id and "id" not in user:
            user["id"] = user_id

        if not user.get("personId"):
            person = auth.get("person") if isinstance(auth.get("person"), dict) else None
            if person is None and isinstance(data.get("person"), dict):
                person = data["person"]
            if isinstance(person, dict):
                user["personId"] = person.get("personId") or person.get("id")

        selected = auth.get("selectedFarm") if isinstance(auth.get("selectedFarm"), dict) else None
        farm = user.get("farm") if isinstance(user.get("farm"), dict) else None
        if isinstance(selected, dict) and (selected.get("farmId") or selected.get("id")):
            farm = dict(selected)
        elif isinstance(farm, dict):
            farm = dict(farm)
        if isinstance(farm, dict):
            if not farm.get("id") and farm.get("farmId"):
                farm["id"] = farm["farmId"]
            if not farm.get("name") and farm.get("alias"):
                farm["name"] = farm["alias"]
            user["farm"] = farm

        horses = auth.get("availableHorses")
        if isinstance(horses, dict):
            user["availableHorses"] = horses

        if not isinstance(user.get("name"), dict) and user.get("displayName"):
            parts = str(user["displayName"]).split(" ", 1)
            user["name"] = {
                "firstName": parts[0],
                "lastName": parts[1] if len(parts) > 1 else "",
            }
        return user

    def _identity(self) -> Dict[str, str]:
        """userId, personId, and farmId required by current command payloads.

        Accepts the normalized login shape and a raw payload that only has
        ``userId`` / ``farmId``, so a missing legacy ``id`` key cannot raise
        KeyError('id').
        """
        user = self.user_data or {}
        user_id = user.get("id") or user.get("userId")
        person_id = user.get("personId") or user_id
        farm = user.get("farm") if isinstance(user.get("farm"), dict) else {}
        farm_id = farm.get("id") or farm.get("farmId")
        if not user_id or not person_id or not farm_id:
            missing = []
            if not user_id:
                missing.append("user id")
            if not person_id:
                missing.append("person id")
            if not farm_id:
                missing.append("farm id")
            raise RuntimeError(
                "HorsePlus login response has no " + ", ".join(missing)
                + ". The account payload no longer includes an 'id' field."
            )
        return {"userId": user_id, "personId": person_id, "farmId": farm_id}

    def ensure_logged_in(self) -> bool:
        """Login if not already authenticated. Returns True on success."""
        if self.user_data:
            return True
        try:
            self.login()
            return True
        except Exception as exc:
            _LOGGER.error("Login failed: %s", exc)
            return False

    def _reauth(self, retry_func, *args, **kwargs):
        """Re-authenticate after session expiry and retry the original call."""
        if self._reauth_in_progress:
            raise RuntimeError("Re-authentication loop detected.")
        _LOGGER.warning("Session expired (401) — re-authenticating...")
        try:
            self._reauth_in_progress = True
            self.login()
            result = retry_func(*args, **kwargs)
            return result
        finally:
            self._reauth_in_progress = False

    # ── Generic request helpers ─────────────────────────────────────────────────

    def _get(self, endpoint: str, **kwargs) -> Any:
        url = f"{BASE_URL}{endpoint}"
        try:
            response = self.session.get(url, **kwargs)
            response.raise_for_status()
            return response.json()
        except requests.HTTPError as exc:
            if exc.response.status_code == 401 and not self._reauth_in_progress:
                return self._reauth(self._get, endpoint, **kwargs)
            self._raise_with_body(exc, endpoint)

    def _post(self, endpoint: str, data: Any = None, **kwargs) -> Any:
        url = f"{BASE_URL}{endpoint}"
        try:
            response = self.session.post(url, json=data, **kwargs)
            response.raise_for_status()
            if response.status_code == 204 or not response.content:
                return {"success": True}
            return response.json()
        except requests.HTTPError as exc:
            if exc.response.status_code == 401 and not self._reauth_in_progress:
                return self._reauth(self._post, endpoint, data, **kwargs)
            self._raise_with_body(exc, endpoint, data)

    @staticmethod
    def _raise_with_body(exc: requests.HTTPError, endpoint: str, data: Any = None) -> None:
        """Log the response body (the server usually explains what went wrong) and
        re-raise with that detail included, instead of the generic requests message."""
        body = ""
        try:
            body = exc.response.text[:2000]
        except Exception:
            pass
        _LOGGER.error(
            "HorsePlus API error on %s (status %s). Request: %s. Response body: %s",
            endpoint, exc.response.status_code if exc.response is not None else "?",
            data, body or "<empty>",
        )
        raise requests.HTTPError(
            f"{exc} — response body: {body or '<empty>'}", response=exc.response
        ) from exc

    # ── Data fetchers ───────────────────────────────────────────────────────────

    def get_facilities(self) -> List[Dict]:
        return self.user_data.get("farm", {}).get("facilities", [])

    def get_horses(self) -> List[Dict]:
        # Current login embeds horses; the old query is absent from the web app.
        horses = (self.user_data or {}).get("availableHorses")
        if isinstance(horses, dict):
            return list(horses.get("own") or []) + list(horses.get("shared") or [])
        identity = self._identity()
        data = self._post("/api/horse-management/get-available-horses-query", {
            "userId": identity["userId"],
            "farmId": identity["farmId"],
        })
        return data.get("own", []) + data.get("shared", [])

    def get_activity_types(self) -> List[Dict]:
        return self._post(
            "/api/facility-reservations/get-preferred-intervals-query",
            self._identity(),
        )

    def get_facility_activities(self, facility_id: str) -> List[Dict]:
        """Return activities observed in recent bookings for this facility."""
        now = datetime.utcnow()
        events = self.get_facility_calendar(
            facility_id,
            (now - timedelta(days=30)).strftime("%Y-%m-%dT00:00:00.000Z"),
            (now + timedelta(days=60)).strftime("%Y-%m-%dT23:59:59.000Z"),
        )
        seen: Dict[str, Dict] = {}
        for event in events:
            if event.get("type") == "FACILITY_RESERVATION":
                act = event.get("facilityReservationActivity")
                if act:
                    act_id = act.get("facilityReservationActivityId")
                    if act_id and act_id not in seen:
                        seen[act_id] = act
        return list(seen.values())

    def get_facility_calendar(self, facility_id: str, date_from: str, date_to: str) -> List[Dict]:
        return self._post("/api/facilities/get-calendar-events-for-facility-query", {
            "facilityId": facility_id,
            "momentRange": {"start": date_from, "end": date_to},
            **self._identity(),
        })

    def get_appointments_for_month(self, year: int, month: int) -> List[Dict]:
        start = datetime(year, month, 1)
        end = (datetime(year + 1, 1, 1) if month == 12 else datetime(year, month + 1, 1)) - timedelta(seconds=1)
        return self._post("/api/dashboard/get-appointments-for-month-query", {
            "momentRange": {
                "start": start.isoformat() + "Z",
                "end": end.isoformat() + "Z",
            },
            **self._identity(),
        })

    def check_availability(self, facility_id: str, start_iso: str, end_iso: str) -> Dict:
        start_dt = datetime.fromisoformat(start_iso.replace("Z", "+00:00"))
        end_dt = datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
        date_from = start_dt.replace(hour=0, minute=0, second=0).strftime("%Y-%m-%dT00:00:00.000Z")
        date_to = end_dt.replace(hour=23, minute=59, second=59).strftime("%Y-%m-%dT23:59:59.000Z")
        events = self.get_facility_calendar(facility_id, date_from, date_to)

        conflicts = []
        for event in events:
            if not isinstance(event, dict):
                continue
            ef, et = self._event_bounds(event)
            ef_dt = self._parse_api_datetime(ef)
            et_dt = self._parse_api_datetime(et)
            if ef_dt is None or et_dt is None:
                continue
            if not (end_dt <= ef_dt or start_dt >= et_dt):
                ctype = event.get("type", "")
                if ctype == "FACILITY_BLOCKER":
                    desc = f"Blocked: {event.get('comment', 'Maintenance')}"
                elif ctype == "FACILITY_RESERVATION":
                    horse = self._event_horse_name(event)
                    desc = f"Already booked by '{horse}'"
                else:
                    desc = ctype
                conflicts.append(desc)
        return {"available": not conflicts, "conflicts": conflicts}

    @staticmethod
    def _event_bounds(event: Dict) -> tuple:
        """Start/end strings for a facility calendar event.

        The current web app reads ``momentRange.start`` / ``momentRange.end``.
        Older captures used top-level ``from`` / ``to``.
        """
        moment = event.get("momentRange")
        if not isinstance(moment, dict):
            reservation = event.get("facilityReservation")
            if isinstance(reservation, dict):
                moment = reservation.get("momentRange")
        if isinstance(moment, dict) and (moment.get("start") or moment.get("end")):
            return moment.get("start") or "", moment.get("end") or ""
        return event.get("from") or "", event.get("to") or ""

    @staticmethod
    def _event_horse_name(event: Dict) -> str:
        if event.get("horseName"):
            return event["horseName"]
        horse = event.get("horse")
        if isinstance(horse, dict) and horse.get("name"):
            return horse["name"]
        reservation = event.get("facilityReservation")
        if isinstance(reservation, dict) and reservation.get("horseName"):
            return reservation["horseName"]
        return "Unknown"

    @staticmethod
    def _parse_api_datetime(value: Any):
        if not isinstance(value, str) or not value:
            return None
        normalized = value.replace(".000000", ".000").replace("Z", "+00:00")
        try:
            return datetime.fromisoformat(normalized)
        except ValueError:
            return None

    def book_facility(
        self,
        facility_id: str,
        horse_id: str,
        start_iso: str,
        end_iso: str,
        activity_id: Optional[str] = None,
        comment: Optional[str] = None,
        check_availability: bool = True,
    ) -> Dict:
        if check_availability:
            avail = self.check_availability(facility_id, start_iso, end_iso)
            if not avail["available"]:
                return {"success": False, "error": "Time slot not available", "conflicts": avail["conflicts"]}

        if not activity_id:
            activities = self.get_activity_types()
            if not activities:
                activities = self.get_facility_activities(facility_id)
            if not activities:
                return {"success": False, "error": "No activity types found"}
            # Prefer the standard paddock activity
            PREFERRED = "0afb5cd8-ad8b-49a7-b6ad-139eced6e006"
            activity_id = next(
                (a["facilityReservationActivityId"] for a in activities if a.get("facilityReservationActivityId") == PREFERRED),
                activities[0]["facilityReservationActivityId"],
            )

        payload = {
            "facilityId": facility_id,
            "facilityReservationActivityId": activity_id,
            "horseId": horse_id,
            "momentRange": {"start": start_iso, "end": end_iso},
            "comment": comment,
            # The current reserve dialog always sends this. A trial run is a
            # separate call; a real booking is isTrialRun false.
            "isTrialRun": False,
            **self._identity(),
        }
        try:
            result = self._post("/api/facility-reservations/reserve-facility-command", payload)
            _LOGGER.info("Booking successful: %s → %s", start_iso, end_iso)
            if not isinstance(result, dict):
                return {"success": True}
            return {"success": True, **result}
        except requests.HTTPError as exc:
            try:
                detail = exc.response.json()
            except Exception:
                detail = exc.response.text[:300]
            _LOGGER.error("Booking failed (%s): %s", exc.response.status_code, detail)
            return {"success": False, "error": str(exc), "detail": detail}
        except Exception as exc:
            _LOGGER.error("Booking error: %s", exc)
            return {"success": False, "error": str(exc)}

    def cancel_reservation(self, reservation_id: str) -> Dict:
        identity = self._identity()
        payload = {
            "facilityReservationId": reservation_id,
            "userId": identity["userId"],
            "farmId": identity["farmId"],
        }
        for endpoint in [
            "/api/facility-reservation/cancel-facility-reservation-command",
            "/api/facility-reservations/cancel",
        ]:
            try:
                return self._post(endpoint, payload)
            except Exception:
                continue
        return {"success": False, "error": "Could not find cancellation endpoint"}

    def get_user_info(self) -> Dict:
        return self.user_data or {}

    def get_farm_info(self) -> Dict:
        return (self.user_data or {}).get("farm", {})
