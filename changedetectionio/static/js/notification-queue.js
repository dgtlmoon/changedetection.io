// The notification activity page (blueprint/settings/notifications/templates/notification-queue.html). Everything there is a
// link or a form and works without this, here is only: the filters as a dialog, the row menus closing again,
// "Copy ID", and the "Items per page" choice applying itself.
$(function () {
    const dialog = document.getElementById('nq-filters');
    if (dialog && dialog.showModal) {
        $(document).on('click', '[data-nq-open-filters]', function () {
            dialog.showModal();
        });
        $(dialog).on('click', '[data-nq-close-filters]', function () {
            dialog.close();
        });
        // A click on the backdrop
        dialog.addEventListener('click', function (e) {
            if (e.target === dialog) dialog.close();
        });
    }

    // Editing a waiting notification: the form is in the page already, shown as a dialog here
    const edit = document.getElementById('nq-edit');
    if (edit && edit.showModal) {
        edit.removeAttribute('open');
        edit.showModal();
        const body = edit.querySelector('textarea');
        if (body) body.focus();
    }

    // A row's menu: closed by a click anywhere else, Escape, or opening another one
    $(document).on('click keydown', function (e) {
        if (e.type === 'keydown' && e.key !== 'Escape') return;
        $('details.nq-menu[open]').each(function () {
            if (e.type === 'keydown' || !this.contains(e.target)) this.open = false;
        });
    });

    $(document).on('click', '[data-nq-copy]', function () {
        const button = this;
        const label = button.querySelector('span');
        const done = function () {
            const before = label.textContent;
            label.textContent = button.dataset.copied;
            setTimeout(function () { label.textContent = before; }, 1500);
        };
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(button.dataset.nqCopy).then(done, done);
        } else {
            done();
        }
    });

    $('[data-nq-autosubmit]').on('change', function () {
        this.form.submit();
    });
});
