
from datetime import datetime, date
from zoneinfo import ZoneInfo
import time
import logging

import gspread

from services.spreadsheet import (
    get_members,
    get_trials,
)


# =========================================================
# CONFIG
# =========================================================

DATE_FORMAT = "%d-%m-%Y"

JAKARTA_TZ = ZoneInfo("Asia/Jakarta")

logger = logging.getLogger(__name__)


# =========================================================
# PACKAGE ACCESS
# =========================================================

PREMIUM_PACKAGES = {
    "6 bulan",
    "12 bulan",
    "lifetime",
}

BASIC_PACKAGES = {
    "1 bulan",
    "mitra hfm",
}


# =========================================================
# NORMALIZE PACKAGE
# =========================================================

def normalize_package(package):

    if package is None:
        return ""

    return str(package).strip().lower()


# =========================================================
# NORMALIZE STATUS
# =========================================================

def normalize_status(status):

    return str(status or "").strip().upper()


# =========================================================
# CHECK FUNDAMENTAL ACCESS
# =========================================================

def has_fundamental_access(member):

    if not member:
        return False

    if not member.get("active", False):
        return False

    package = normalize_package(
        member.get("package", "")
    )

    return package in PREMIUM_PACKAGES


# =========================================================
# CHECK COMBINED AI ACCESS
# =========================================================

def has_combined_access(member):

    return has_fundamental_access(member)


# =========================================================
# CHECK SMC ACCESS
# =========================================================

def has_smc_access(member):

    if not member:
        return False

    return bool(
        member.get("active", False)
    )


# =========================================================
# GET SHEET DATA WITH RETRY
# =========================================================

def _get_data_with_retry(
    getter,
    label,
    max_retries=3,
    retry_delay=2,
):
    """
    Mengambil data Google Sheets dengan retry.
    """

    for attempt in range(1, max_retries + 1):

        try:

            return getter()

        except gspread.exceptions.APIError as exc:

            logger.warning(
                "%s Google Sheets error | attempt=%s/%s | %s",
                label,
                attempt,
                max_retries,
                exc,
            )

            if attempt < max_retries:

                time.sleep(
                    retry_delay * attempt
                )

        except Exception:

            logger.exception(
                "%s gagal mengambil data.",
                label,
            )

            if attempt < max_retries:

                time.sleep(
                    retry_delay * attempt
                )

    logger.error(
        "%s gagal setelah %s percobaan.",
        label,
        max_retries,
    )

    return None


def _get_members_with_retry():

    return _get_data_with_retry(
        get_members,
        "MEMBERS",
    )


def _get_trials_with_retry():

    return _get_data_with_retry(
        get_trials,
        "TRIALS",
    )


# =========================================================
# PARSE MEMBERSHIP EXPIRED DATE
# =========================================================

def _parse_expired_date(value):

    if value is None:
        return None

    value = str(value).strip()

    if not value:
        return None

    try:

        return datetime.strptime(
            value,
            DATE_FORMAT,
        )

    except ValueError:

        return None


# =========================================================
# PARSE TRIAL DATETIME
# =========================================================

def _parse_trial_datetime(value):
    """
    Membaca waktu trial dari Google Sheets.

    Mendukung beberapa format umum:
    - 26-12-2026 10:30:00
    - 26/12/2026 10:30:00
    - 2026-12-26 10:30:00
    - ISO 8601
    - ISO 8601 dengan timezone

    Jika waktu tidak memiliki timezone,
    dianggap sebagai waktu Asia/Jakarta.
    """

    if value is None:
        return None

    value = str(value).strip()

    if not value:
        return None

    formats = [
        "%d-%m-%Y %H:%M:%S",
        "%d-%m-%Y %H:%M",
        "%d/%m/%Y %H:%M:%S",
        "%d/%m/%Y %H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
    ]

    parsed = None

    for fmt in formats:

        try:

            parsed = datetime.strptime(
                value,
                fmt,
            )

            break

        except ValueError:
            continue

    if parsed is None:

        try:

            parsed = datetime.fromisoformat(
                value.replace("Z", "+00:00")
            )

        except ValueError:

            logger.warning(
                "Format waktu trial tidak dikenali: %s",
                value,
            )

            return None

    if parsed.tzinfo is None:

        parsed = parsed.replace(
            tzinfo=JAKARTA_TZ
        )

    return parsed.astimezone(
        JAKARTA_TZ
    )


# =========================================================
# IS LIFETIME PACKAGE
# =========================================================

def is_lifetime_package(package):

    return (
        normalize_package(package)
        == "lifetime"
    )


# =========================================================
# FIND LATEST VALID PAID MEMBERSHIP
# =========================================================

def _find_paid_membership(user_rows):
    """
    Mengambil membership ACTIVE yang masih berlaku.

    Membership tidak aktif atau expired tidak boleh
    mengalahkan membership ACTIVE yang masih berlaku.
    """

    now = datetime.now(JAKARTA_TZ)
    today = now.date()

    valid = []

    for row in user_rows:

        package = normalize_package(
            row.get("paket")
            or row.get("broker", "")
        )

        status = normalize_status(
            row.get("status")
        )

        if status != "ACTIVE":
            continue

        if is_lifetime_package(package):

            valid.append(
                (datetime.max, row)
            )

            continue

        expired = _parse_expired_date(
            row.get("expired", "")
        )

        if expired is None:
            continue

        # Mempertahankan aturan membership sebelumnya:
        # expired harus lebih besar dari tanggal hari ini.
        if expired.date() > today:

            valid.append(
                (
                    expired.replace(tzinfo=JAKARTA_TZ),
                    row,
                )
            )

    if not valid:
        return None

    return max(
        valid,
        key=lambda item: item[0],
    )[1]


# =========================================================
# FIND ACTIVE TRIAL
# =========================================================

def _find_active_trial(user_rows):
    """
    Mengambil trial yang statusnya ACTIVE dan
    trial_expired masih lebih besar dari waktu sekarang.
    """

    now = datetime.now(JAKARTA_TZ)

    valid_trials = []

    for trial in user_rows:

        status = normalize_status(
            trial.get("status")
        )

        if status != "ACTIVE":
            continue

        expired = _parse_trial_datetime(
            trial.get("trial_expired")
        )

        if expired is None:
            continue

        if expired > now:

            valid_trials.append(
                (expired, trial)
            )

    if not valid_trials:
        return None

    return max(
        valid_trials,
        key=lambda item: item[0],
    )[1]


# =========================================================
# BUILD MEMBER RESULT
# =========================================================

def _build_member_result(
    package,
    expired,
    username="",
    data=None,
    access_type="membership",
):
    return {
        "found": True,
        "active": True,
        "expired": expired,
        "package": package,
        "username": username,
        "access_type": access_type,
        "data": data or {},
    }


# =========================================================
# CHECK MEMBER
# =========================================================

def check_member(telegram_id):
    """
    Memeriksa akses berdasarkan Telegram ID.

    Urutan:
    1. Membership berbayar ACTIVE.
    2. Trial ACTIVE.
    3. Riwayat membership/trial ditemukan tetapi tidak aktif.
    4. User tidak ditemukan.

    Trial memiliki benefit setara paket 1 Bulan.
    Trial tidak mendapat akses Fundamental atau Combined AI.
    """

    members = _get_members_with_retry()

    if members is None:

        return {
            "found": False,
            "active": False,
            "expired": None,
            "package": None,
            "error": "spreadsheet_unavailable",
        }

    trials = _get_trials_with_retry()

    if trials is None:

        return {
            "found": False,
            "active": False,
            "expired": None,
            "package": None,
            "error": "spreadsheet_unavailable",
        }

    telegram_id = str(telegram_id).strip()

    member_rows = [
        row
        for row in members
        if str(row.get("telegram_id", "")).strip() == telegram_id
    ]

    trial_rows = [
        row
        for row in trials
        if str(row.get("telegram_id", "")).strip() == telegram_id
    ]

    # =====================================================
    # ACTIVE PAID MEMBERSHIP
    # =====================================================

    paid_member = _find_paid_membership(
        member_rows
    )

    if paid_member:

        package = (
            paid_member.get("paket")
            or paid_member.get("broker", "")
        )

        return _build_member_result(
            package=package,
            expired=paid_member.get("expired", ""),
            username=paid_member.get("username", ""),
            data=paid_member,
            access_type="membership",
        )

    # =====================================================
    # ACTIVE TRIAL
    # =====================================================

    active_trial = _find_active_trial(
        trial_rows
    )

    if active_trial:

        return _build_member_result(
            package="1 bulan",
            expired=active_trial.get("trial_expired", ""),
            username=active_trial.get("username", ""),
            data=active_trial,
            access_type="trial",
        )

    # =====================================================
    # HISTORY FOUND BUT EXPIRED / INACTIVE
    # =====================================================

    if member_rows or trial_rows:

        latest_member = None

        if member_rows:

            latest_member = member_rows[-1]

        latest_trial = None

        if trial_rows:

            latest_trial = trial_rows[-1]

        if latest_member:

            package = (
                latest_member.get("paket")
                or latest_member.get("broker", "")
            )

            return {
                "found": True,
                "active": False,
                "expired": latest_member.get("expired"),
                "package": package,
                "username": latest_member.get("username", ""),
                "access_type": "membership",
                "data": latest_member,
            }

        return {
            "found": True,
            "active": False,
            "expired": (
                latest_trial.get("trial_expired")
                if latest_trial
                else None
            ),
            "package": "1 bulan",
            "username": (
                latest_trial.get("username", "")
                if latest_trial
                else ""
            ),
            "access_type": "trial",
            "data": latest_trial or {},
        }

    # =====================================================
    # NOT FOUND
    # =====================================================

    return {
        "found": False,
        "active": False,
        "expired": None,
        "package": None,
    }


# =========================================================
# GET ACTIVE MEMBERS
# =========================================================

def get_active_members():
    """
    Mengambil gabungan:
    - Membership berbayar yang masih ACTIVE.
    - Trial yang masih ACTIVE.

    Trial dikembalikan dengan package = '1 bulan'
    agar benefit-nya sama dengan paket 1 Bulan.
    """

    members = _get_members_with_retry()

    if members is None:

        logger.error(
            "Tidak bisa mengambil Members dari Google Sheets."
        )

        return None

    trials = _get_trials_with_retry()

    if trials is None:

        logger.error(
            "Tidak bisa mengambil Trials dari Google Sheets."
        )

        return None

    grouped_members = {}

    for member in members:

        telegram_id = str(
            member.get("telegram_id", "")
        ).strip()

        if not telegram_id:
            continue

        grouped_members.setdefault(
            telegram_id,
            [],
        ).append(member)

    grouped_trials = {}

    for trial in trials:

        telegram_id = str(
            trial.get("telegram_id", "")
        ).strip()

        if not telegram_id:
            continue

        grouped_trials.setdefault(
            telegram_id,
            [],
        ).append(trial)

    all_ids = (
        set(grouped_members.keys())
        | set(grouped_trials.keys())
    )

    result = []

    for telegram_id in all_ids:

        paid_member = _find_paid_membership(
            grouped_members.get(telegram_id, [])
        )

        if paid_member:

            paid_member = dict(paid_member)

            paid_member["active"] = True
            paid_member["package"] = (
                paid_member.get("paket")
                or paid_member.get("broker", "")
            )
            paid_member["access_type"] = "membership"

            result.append(paid_member)

            continue

        active_trial = _find_active_trial(
            grouped_trials.get(telegram_id, [])
        )

        if active_trial:

            trial_member = dict(active_trial)

            trial_member["active"] = True
            trial_member["package"] = "1 bulan"
            trial_member["paket"] = "1 bulan"
            trial_member["access_type"] = "trial"

            result.append(trial_member)

    logger.info(
        "ACTIVE ACCESS | total=%s",
        len(result),
    )

    return result


# =========================================================
# MANUAL SIGNAL PACKAGE LIMIT
# =========================================================

def get_manual_signal_limit(member):
    """
    Aturan kuota tetap seperti sebelumnya.

    1 Tahun / 12 Bulan: 2 kali per hari.
    3 Tahun / 36 Bulan: 5 kali per hari.

    1 Bulan dan trial tidak mendapatkan kuota.
    Admin tetap ditangani terpisah di handlers/signal.py.
    """

    if not member or not member.get("active", False):
        return 0

    package = normalize_package(
        member.get("package")
        or member.get("paket")
        or member.get("broker")
        or ""
    )

    package = " ".join(
        package.replace("_", " ").split()
    )

    limits = {
        "1 tahun": 2,
        "12 bulan": 2,
        "3 tahun": 5,
        "36 bulan": 5,
    }

    return limits.get(package, 0)
