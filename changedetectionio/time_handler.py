import os

from enum import IntEnum


def default_timezone_name(configured=None):
    """
    Resolve the scheduler's default IANA timezone name. Never returns None/''.

    `scheduler_timezone_default` is initialised to None in model/App.py, so the
    key always EXISTS with a None value. That makes the common idiom

        settings['application'].get('scheduler_timezone_default', os.getenv('TZ', 'UTC'))

    silently return None - dict.get() only falls back when the key is absent,
    not when its value is None. The None then reaches is_within_schedule(),
    which does `tz_name.strip()` and raises AttributeError.

    Args:
        configured: the stored setting value (may be None or empty)

    Returns:
        str: a non-empty timezone name, falling back to $TZ then 'UTC'
    """
    return (configured or os.getenv('TZ') or 'UTC').strip() or 'UTC'


class Weekday(IntEnum):
    """Enumeration for days of the week."""
    Monday = 0
    Tuesday = 1
    Wednesday = 2
    Thursday = 3
    Friday = 4
    Saturday = 5
    Sunday = 6

def am_i_inside_time(
        day_of_week: str,
        time_str: str,
        timezone_str: str,
        duration: int = 15,
) -> bool:
    """
    Determines if the current time falls within a specified time range.

    Parameters:
        day_of_week (str): The day of the week (e.g., 'Monday').
        time_str (str): The start time in 'HH:MM' format.
        timezone_str (str): The timezone identifier (e.g., 'Europe/Berlin').
        duration (int, optional): The duration of the time range in minutes. Default is 15.

    Returns:
        bool: True if the current time is within the time range, False otherwise.
    """
    import arrow
    # Parse the target day of the week
    try:
        target_weekday = Weekday[day_of_week.capitalize()]
    except KeyError:
        raise ValueError(f"Invalid day_of_week: '{day_of_week}'. Must be a valid weekday name.")

    # Parse the start time
    try:
        hour, minute = map(int, time_str.split(':'))
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError
    except (ValueError, AttributeError):
        raise ValueError(f"Invalid time_str: '{time_str}'. Must be in 'HH:MM' format.")

    # Get the current time in the specified timezone
    try:
        now_tz = arrow.now(timezone_str.strip())
    except Exception as e:
        raise ValueError(f"Invalid timezone_str: '{timezone_str}'. Must be a valid timezone identifier.")

    # Check if the current day matches the target day or overlaps due to duration
    current_weekday = now_tz.weekday()
    # Create start datetime for today in target timezone
    start_datetime_tz = now_tz.replace(hour=hour, minute=minute, second=0, microsecond=0)

    # Handle previous day's overlap
    if target_weekday == (current_weekday - 1) % 7:
        # Calculate start and end times for the overlap from the previous day
        start_datetime_tz = start_datetime_tz.shift(days=-1)
        end_datetime_tz = start_datetime_tz.shift(minutes=duration)
        if start_datetime_tz <= now_tz <= end_datetime_tz:
            return True

    # Handle current day's range
    if target_weekday == current_weekday:
        end_datetime_tz = start_datetime_tz.shift(minutes=duration)
        if start_datetime_tz <= now_tz <= end_datetime_tz:
            return True

    # Handle next day's overlap
    if target_weekday == (current_weekday + 1) % 7:
        end_datetime_tz = start_datetime_tz.shift(minutes=duration)
        if now_tz < start_datetime_tz and now_tz.shift(days=1) <= end_datetime_tz:
            return True

    return False


def _schedule_day(time_schedule_limit, day_name):
    """The settings of a day, or None when it is off. A day that is on but lacks a part raises ValueError."""
    # A day the schedule leaves out is not a day it is switched on for: the REST API and
    # older saved data do not have to name all seven.
    day_schedule = time_schedule_limit.get(day_name.lower()) or {}
    if not day_schedule.get('enabled'):
        return None

    # The edit form always saves a start time and both parts of the duration, and the API
    # refuses a day without them. A day stored before the API checked this can still lack
    # one: say which, the caller logs it and skips the check.
    duration = day_schedule.get('duration') or {}
    missing = [name for name, value in (('start_time', day_schedule.get('start_time')),
                                        ('duration.hours', duration.get('hours')),
                                        ('duration.minutes', duration.get('minutes')))
               if value in (None, '')]
    if missing:
        raise ValueError(f"Schedule for {day_name} has no {', '.join(missing)}")

    return {
        'day_of_week': day_name,
        'time_str': day_schedule['start_time'],
        'duration': int(duration['hours']) * 60 + int(duration['minutes']),
    }


def is_within_schedule(time_schedule_limit, default_tz="UTC"):
    """
    Check if the current time is within a scheduled time window.

    Parameters:
        time_schedule_limit (dict): Schedule configuration with timezone, day settings, etc.
        default_tz (str): Default timezone to use if not specified. Default is 'UTC'.

    Returns:
        bool: True if current time is within the schedule, False otherwise.
    """
    import arrow
    if time_schedule_limit and time_schedule_limit.get('enabled'):
        # Get the timezone the time schedule is in, so we know what day it is there
        tz_name = time_schedule_limit.get('timezone')
        if not tz_name:
            tz_name = default_tz
        tz_name = tz_name.strip()

        # Get current day name in the target timezone
        now_in_tz = arrow.now(tz_name)
        today = _schedule_day(time_schedule_limit, now_in_tz.format('dddd'))
        if today and am_i_inside_time(timezone_str=tz_name, **today):
            return True

        # A window that started yesterday can still be open after midnight, also when
        # today is not switched on
        try:
            yesterday = _schedule_day(time_schedule_limit, now_in_tz.shift(days=-1).format('dddd'))
        except ValueError:
            # Yesterday's incomplete settings were logged yesterday, they do not stop today
            yesterday = None
        if yesterday and am_i_inside_time(timezone_str=tz_name, **yesterday):
            return True

    return False
