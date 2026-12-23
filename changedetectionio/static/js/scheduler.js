function getTimeInTimezone(timezone) {
    const now = new Date();
    const options = {
        timeZone: timezone,
        weekday: 'long',
        year: 'numeric',
        hour12: false,
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
    };

    const formatter = new Intl.DateTimeFormat('en-US', options);
    return formatter.format(now);
}

$(document).ready(function () {

    const timezone_text_widget = $("input[id*='time_schedule_limit-timezone']")

    toggleVisibility('#time_schedule_limit-enabled, #requests-time_schedule_limit-enabled', '#schedule-day-limits-wrapper', true)

    setInterval(() => {
        // The time zone field is not in the page until the time zone settings are confirmed, nothing to show then
        if (!timezone_text_widget.length) {
            return;
        }
        let success = true;
        try {
            // Show the current local time according to either placeholder or entered TZ name
            if (timezone_text_widget.val().length) {
                $('#local-time-in-tz').text(getTimeInTimezone(timezone_text_widget.val()));
            } else {
                // So maybe use what is in the placeholder (which will be the default settings)
                $('#local-time-in-tz').text(getTimeInTimezone(timezone_text_widget.attr('placeholder')));
            }
        } catch (error) {
            success = false;
            $('#local-time-in-tz').text("");
            console.error(timezone_text_widget.val())
        }

        $(timezone_text_widget).toggleClass('error', !success);

    }, 500);

    // Says on each day that is on when its duration goes past midnight, the watch is checked until it is over
    function updateNextDayNotes() {
        $("li.day-schedule").each(function () {
            const $schedule = $(this);
            const [startHours, startMinutes] = ($schedule.find("input[type='time']").val() || '00:00').split(":").map(Number);
            const durationHours = parseInt($schedule.find("select[name*='-duration-hours']").val(), 10) || 0;
            const durationMinutes = parseInt($schedule.find("select[name*='-duration-minutes']").val(), 10) || 0;
            const endMinutes = (startHours + durationHours) * 60 + startMinutes + durationMinutes;

            $schedule.find('.runs-into-next-day').toggle($schedule.find("input[type='checkbox']").is(":checked") && endMinutes > 1440);
        });
    }

    $('#schedule-day-limits-wrapper').on('change', 'input, select', updateNextDayNotes);
    updateNextDayNotes();

    $('table[id*="time_schedule_limit-saturday"], table[id*="time_schedule_limit-sunday"]').addClass("weekend-day")

    // Presets [weekend] [business hours] etc
    $(document).on('click', '[data-template].set-schedule', function () {
        // Get the value of the 'data-template' attribute
        switch ($(this).attr('data-template')) {
            case 'business-hours':
                $('.day-schedule table:not(.weekend-day) input[type="time"]').val('09:00')
                $('.day-schedule table:not(.weekend-day) select[id*="-duration-hours"]').val('8');
                $('.day-schedule table:not(.weekend-day) select[id*="-duration-minutes"]').val('0');
                $('.day-schedule input[id*="-enabled"]').prop('checked', true);
                $('.day-schedule .weekend-day input[id*="-enabled"]').prop('checked', false);
                break;
            case 'weekend':
                $('.day-schedule .weekend-day input[type="time"][id$="start-time"]').val('00:00')
                $('.day-schedule .weekend-day select[id*="-duration-hours"]').val('24');
                $('.day-schedule .weekend-day select[id*="-duration-minutes"]').val('0');
                $('.day-schedule input[id*="-enabled"]').prop('checked', false);
                $('.day-schedule .weekend-day input[id*="-enabled"]').prop('checked', true);
                break;
            case 'reset':

                $('.day-schedule input[type="time"]').val('00:00')
                $('.day-schedule select[id*="-duration-hours"]').val('24');
                $('.day-schedule select[id*="-duration-minutes"]').val('0');
                $('.day-schedule input[id*="-enabled"]').prop('checked', true);
                break;
        }
        updateNextDayNotes();
    });
});
