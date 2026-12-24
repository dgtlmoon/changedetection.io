// A plugin can know which processor suits a URL (the processor_for_url hook): select it while the URL is typed.
// Once somebody chose one themselves it is left alone.
$(function () {
    const $url = $('input#url[data-processor-for-url]');
    const $form = $url.closest('form');
    const radios = () => $form.find('input[name="processor"]');
    const before = radios().filter(':checked').val();
    // A form that came back because it could not be saved has the processor that was chosen in it
    let chosen = $form.is('[data-shown-again]'), timer, asked = '';

    function select(name) {
        radios().filter((i, radio) => radio.value === name).prop('checked', true);
    }

    function ask() {
        const url = $url.val().trim();
        if (chosen || url === asked) {
            return;
        }
        asked = url;
        $.getJSON($url.data('processor-for-url'), {url: url}).done((answer) => {
            if (!chosen && url === asked) {
                select(answer.processor || before);
            }
        });
    }

    radios().on('change', () => { chosen = true; });
    $url.on('input', () => {
        clearTimeout(timer);
        timer = setTimeout(ask, 200);
    });
    ask();
});
