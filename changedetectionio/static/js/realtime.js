// Socket.IO client-side integration for changedetection.io

$(document).ready(function () {

    function reapplyTableStripes() {
        $('.watch-table tbody tr').each(function(index) {
            $(this).removeClass('pure-table-odd pure-table-even');
            $(this).addClass(index % 2 === 0 ? 'pure-table-odd' : 'pure-table-even');
        });
    }

    function bindSocketHandlerButtonsEvents(socket) {
        // Delegated: the rows are put in again when the server sends them (watch_row), their buttons with them
        $(document).on('click.socketHandlerNamespace', '.ajax-op', function (e) {
            e.preventDefault();
            const op = $(this).data('op');
            const uuid = $(this).closest('tr').data('watch-uuid');
            
            console.log(`Socket.IO: Sending watch operation '${op}' for UUID ${uuid}`);
            
            // Emit the operation via Socket.IO
            socket.emit('watch_operation', {
                'op': op,
                'uuid': uuid
            });
            
            return false;
        });


        // Only the actual operation buttons carry name="op"; this excludes UI-only
        // buttons in the bar such as "Invert" (client-side selection toggle).
        $('#checkbox-operations button[name="op"]').on('click.socketHandlerNamespace', function (e) {
            e.preventDefault();
            const $button = $(this);
            const op = $button.val();
            // The cross-page selection store (watch-overview.js) is the source of
            // truth when present — it includes rows selected on other pages, not
            // just the visible checked boxes. Fall back to the DOM if absent.
            const watchSel = window.cdioWatchSelection;
            const checkedUuids = watchSel
                ? watchSel.all()
                : $('input[name="uuids"]:checked').map(function () {
                    return this.value.trim();
                }).get();

            // Check if this button requires confirmation
            console.log('Button clicked, op:', op, 'requires-confirm:', $button.is('[data-requires-confirm]'));
            if ($button.is('[data-requires-confirm]')) {
                console.log('Showing modal confirmation for operation:', op);
                const config = {
                    type: $button.data('confirm-type') || 'danger',
                    title: $button.data('confirm-title') || 'Confirm Action',
                    message: $button.data('confirm-message') || '<p>Are you sure you want to proceed?</p>',
                    confirmText: $button.data('confirm-button') || 'Confirm',
                    cancelText: $button.data('cancel-button') || 'Cancel',
                    onConfirm: function() {
                        console.log(`Socket.IO: Sending watch operation '${op}' for UUIDs:`, checkedUuids);
                        socket.emit('checkbox-operation', {
                            op: op,
                            uuids: checkedUuids,
                            extra_data: $('#op_extradata').val()
                        });
                        // Keep the rows selected after the operation so further
                        // actions can be applied to the same selection — except
                        // delete, where the rows (and their UUIDs) are now gone.
                        if (op === 'delete' && watchSel) {
                            watchSel.clear();
                            if (watchSel.refreshUI) watchSel.refreshUI();
                        }
                    }
                };
                ModalDialog.confirm(config);
            } else {
                console.log(`Socket.IO: Sending watch operation '${op}' for UUIDs:`, checkedUuids);
                socket.emit('checkbox-operation', {
                    op: op,
                    uuids: checkedUuids,
                    extra_data: $('#op_extradata').val()
                });
                // Keep the rows selected after the operation so further actions
                // can be applied to the same selection.
            }

            return false;
        });

    }


    // The watch rows listed on this page, plus the watch this page is about (edit, preview, history..)
    function watchUuidsOnThisPage() {
        const uuids = new Set();
        document.querySelectorAll('[data-watch-uuid]').forEach(function (el) {
            uuids.add(el.dataset.watchUuid);
        });
        (window.location.href.match(/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/gi) || []).forEach(function (uuid) {
            uuids.add(uuid);
        });
        return Array.from(uuids);
    }

    // A count for a small sidebar badge: "999+" past 999, so the badge never outgrows its place.
    // Same rule as the format_count_capped template filter.
    const cappedCount = (n) => (n > 999 ? '999+' : String(n));

    // Cache DOM elements for performance.
    // queue-size-int is a class (not an id) because the count is rendered in
    // BOTH the desktop sidebar and the hamburger drawer — keep them in sync.
    const queueBubble = document.getElementById('queue-bubble');
    const queueSizeNodes = document.querySelectorAll('.queue-size-int');
    // "Checking now" count - rendered in both the desktop sidebar and the hamburger drawer.
    const checkingNowNodes = document.querySelectorAll('.checking-now-int');
    // Only try to connect if authentication isn't required or user is authenticated
    // The 'is_authenticated' variable will be set in the template
    if (typeof is_authenticated !== 'undefined' ? is_authenticated : true) {
        // Try to create the socket connection to the SocketIO server - if it fails, the site will still work normally
        try {
            // Connect to Socket.IO on the same host/port, with path from template
            // Set when the page is being left, see 'pagehide' below
            let leavingPage = false;
            const socket = io({
                path: socketio_url,  // This will be the path prefix like "/app/socket.io" from the template
                transports: ['websocket', 'polling'],
                reconnectionDelay: 3000,
                reconnectionAttempts: 25
            });

            // Expose the socket so other pages can attach their own listeners
            // (e.g. the queue page reacts to watch_update / queue_size events).
            window.cdioSocket = socket;

            // Any message at all from the server is a sign of life: the header's "Running" dot pulses for it
            // (toggle-theme.js). The server sends nothing on a timer, so a quiet install leaves the dot still.
            socket.onAny(function () {
                if (window.cdioActivity) window.cdioActivity();
            });
            document.dispatchEvent(new CustomEvent('cdio:socket-ready', { detail: { socket: socket } }));

            // Connection status logging
            socket.on('connect', function () {
                $('#realtime-conn-error').hide();
                console.log('Socket.IO connected with path:', socketio_url);
                console.log('Socket transport:', socket.io.engine.transport.name);
                bindSocketHandlerButtonsEvents(socket);
                // Per-watch events are only sent for the watches this page says it is showing. Sent on every
                // (re)connect, the server forgets it when the connection drops.
                // A watch list also asks for the rows themselves, as the list filtered by its group shows them
                const subscription = {uuids: watchUuidsOnThisPage()};
                if (document.querySelector('.watch-table tr[data-watch-uuid]')) {
                    const pageParams = new URLSearchParams(window.location.search);
                    // One group open (in the address or remembered): its rows link back to it. Several: none do
                    const lister = document.getElementById('tag-lister');
                    const groups = lister ? (lister.dataset.groups || '') : (pageParams.get('tag') || '');
                    subscription.rows_for_tag = groups.includes(',') ? '' : groups;
                    // And the processor it is filtered by, whose badge is shown active
                    subscription.rows_for_processor = (pageParams.get('processor') || '').trim();
                    // And under which sub-path this page is served (example.com/our-changedetection/), so the
                    // addresses in a row start as the ones in this page do. It is the start of this connection's path.
                    subscription.rows_url_prefix = socketio_url.replace(/\/socket\.io$/, '');
                }
                socket.emit('watch-subscribe', subscription);
            });

            socket.on('connect_error', function(error) {
                console.error('Socket.IO connection error:', error);
            });

            socket.on('connect_timeout', function() {
                console.error('Socket.IO connection timeout');
            });

            socket.on('error', function(error) {
                console.error('Socket.IO error:', error);
            });

            socket.on('disconnect', function (reason) {
                console.log('Socket.IO disconnected, reason:', reason);
                $(document).off('click.socketHandlerNamespace', '.ajax-op');
                $('#checkbox-operations button[name="op"]').off('.socketHandlerNamespace');
                // Not while the page is being left: that is us closing the connection, nothing is offline
                if (!leavingPage) {
                    $('#realtime-conn-error').show();
                }
            });

            // Tell the server we're leaving cleanly so it can release the connection
            // immediately rather than waiting for a timeout.
            // 'pagehide' and not 'beforeunload': that one also fires when the page is not left after all (a download
            // link, a "leave this page?" question answered with no), which closed the connection of a page still in use.
            // Hard kills, crashes and network drops will still timeout normally on the server.
            window.addEventListener('pagehide', function () {
                leavingPage = true;
                // A connection that is changing how it talks to the server at this moment (long polling to
                // WebSocket) has nothing open to say goodbye on, and throws. The server drops it after its timeout.
                try {
                    socket.disconnect();
                } catch (error) {
                    console.log('Socket.IO not told about leaving:', error.message);
                }
            });

            // Back to a page the browser kept (back/forward): it is in use again
            window.addEventListener('pageshow', function (event) {
                if (event.persisted) {
                    leavingPage = false;
                    socket.connect();
                }
            });

            socket.on('queue_size', function (data) {
                console.log(`${data.event_timestamp} - Queue size update: ${data.q_length}`);
                const formattedCount = cappedCount(parseInt(data.q_length) || 0);
                // Hidden at 0, so a bubble on the rail always means there is something
                const queueLength = parseInt(data.q_length) || 0;
                queueSizeNodes.forEach(node => {
                    node.textContent = formattedCount;
                    node.style.display = queueLength > 0 ? '' : 'none';
                });
                document.body.classList.toggle('has-queue', parseInt(data.q_length) > 0);

                // Update queue bubble in action sidebar
                //if (queueBubble) {
                if (0) {
                    const count = parseInt(data.q_length) || 0;
                    const oldCount = parseInt(queueBubble.getAttribute('data-count')) || 0;

                    if (count > 0) {
                        // Format number according to browser locale
                        const formatter = new Intl.NumberFormat(navigator.language);
                        queueBubble.textContent = formatter.format(count);
                        queueBubble.setAttribute('data-count', count);
                        queueBubble.classList.add('visible');

                        // Add large-number class for numbers > 999
                        if (count > 999) {
                            queueBubble.classList.add('large-number');
                        } else {
                            queueBubble.classList.remove('large-number');
                        }

                        // Pulse animation if count changed
                        if (count !== oldCount) {
                            queueBubble.classList.remove('pulse');
                            // Force reflow to restart animation
                            void queueBubble.offsetWidth;
                            queueBubble.classList.add('pulse');
                        }
                    } else {
                        // Hide bubble when queue is empty
                        queueBubble.classList.remove('visible', 'pulse', 'large-number');
                        queueBubble.setAttribute('data-count', '0');
                    }
                }
            })

            socket.on('checking_now', function (data) {
                console.log(`${data.event_timestamp} - Checking now update: ${data.count}`);
                const formattedCount = parseInt(data.count).toLocaleString() || 'None';
                checkingNowNodes.forEach(node => { node.textContent = formattedCount; });
                document.body.classList.toggle('is-checking-now', parseInt(data.count) > 0);
            })

            // Listen for operation results
            socket.on('operation_result', function (data) {
                if (data.success) {
                    console.log(`Socket.IO: Operation '${data.operation}' completed successfully for UUID ${data.uuid}`);
                } else {
                    console.error(`Socket.IO: Operation failed: ${data.error}`);
                    alert(i18nT('requestProblem', 'There was a problem processing the request: %(error)s').split('%(error)s').join(data.error));
                }
            });

            // Server-driven feedback for bulk checkbox operations (real count / error from the server)
            socket.on('toast', function (data) {
                if (data && data.message && window.Toast) {
                    const fn = window.Toast[data.type] || window.Toast.info;
                    fn(data.message);
                }
            });

            socket.on('watch_small_status_comment', function (data) {
                console.log(`Socket.IO: Operation  watch_small_status_comment'${data.uuid}' status ${data.status}`);
                $('tr[data-watch-uuid="' + data.uuid + '"] td.last-checked .status-text').html("&nbsp;").text(data.status);
            });

            socket.on('notification_event', function (data) {
                console.log(`Stub handler for notification_event ${data.watch_uuid}`)
            });

            socket.on('watch_deleted', function (data) {
                $('tr[data-watch-uuid="' + data.uuid + '"] td').fadeOut(500, function () {
                    $(this).closest('tr').remove();
                    reapplyTableStripes();
                });
            });

            // So that the favicon is only updated when the server has written the scraped favicon to disk.
            socket.on('watch_bumped_favicon', function (watch) {
                const $watchRow = $(`tr[data-watch-uuid="${watch.uuid}"]`);
                if ($watchRow.length) {
                    $watchRow.addClass('has-favicon');
                    // Because the event could be emitted from a process that is outside the app context, url_for() might not work.
                    // Lets use url_for at template generation time to give us a PLACEHOLDER instead
                    let favicon_url = favicon_baseURL.replace('/PLACEHOLDER', `/${watch.uuid}?cache=${watch.event_timestamp}`);
                    console.log(`Setting favicon for UUID - ${watch.uuid} - ${favicon_url}`);
                    $('img.favicon', $watchRow).attr('src', favicon_url);
                }
            })

            socket.on('general_stats_update', function (general_stats) {
                // Drives the "Mark all viewed" button, which is always in the DOM and revealed by
                // this class (see body.has-any-unviewed in _watch_table.scss). Emitted whenever a
                // worker finishes a watch, and once after bulk ops like mark-all-viewed - so every
                // open tab shows/hides the button without needing a reload.
                document.body.classList.toggle('has-any-unviewed', general_stats.unread_changes_count !== 0);
                $('#watch-table-wrapper').toggleClass("has-unread-changes", general_stats.unread_changes_count !==0)
                $('#watch-table-wrapper').toggleClass("has-error", general_stats.count_errors !== 0)
                // NB: the watch-list status .seg counts (unread/errors/deals) are
                // server-rendered and SCOPED to the current tag/processor/search, so we
                // deliberately don't overwrite them here with these GLOBAL totals — doing
                // so would show e.g. the whole-list unread count on a filtered view.

                // The left-rail "Page Watches" unread badge IS global — keep it live.
                const unreadText = cappedCount(general_stats.unread_changes_count);
                $('.js-unread-count').text(unreadText).toggle(general_stats.unread_changes_count !== 0);
            });

            // A watch was updated (a check started or ended, it was paused, put in a group ...): its row, as the
            // server draws it for the watch list, takes the place of the one on the page. One renderer, so the
            // page cannot drift from what a reload would show.
            const rowsLastPutIn = {};
            const rowsLastEventTimestamp = {};
            socket.on('watch_row', function (data) {
                const current = document.querySelector('tr[data-watch-uuid="' + data.uuid + '"]');
                if (!current) {
                    return;
                }
                // Rows rendered concurrently can arrive out of order. An older queued/checking row must not
                // replace the newer state just because it was delivered last. Record the timestamp before the
                // duplicate-HTML check too, so a newer identical row still protects against older later arrivals.
                if (data.event_timestamp < (rowsLastEventTimestamp[data.uuid] || 0)) {
                    return;
                }
                rowsLastEventTimestamp[data.uuid] = data.event_timestamp;
                if (rowsLastPutIn[data.uuid] === data.html) {
                    return;
                }
                const holder = document.createElement('tbody');
                holder.innerHTML = data.html;
                const fresh = holder.querySelector('tr');
                // A row for a table with other columns than this page has (a first Restock & Price watch was
                // added since the page loaded): a reload away, not something to put in this table
                if (!fresh || fresh.children.length !== current.children.length) {
                    return;
                }
                rowsLastPutIn[data.uuid] = data.html;
                // What only the page knows goes over to the new row: the tick of its checkbox
                const wasTicked = current.querySelector('input[name="uuids"]');
                const tick = fresh.querySelector('input[name="uuids"]');
                if (wasTicked && tick) {
                    tick.checked = wasTicked.checked;
                }
                // The favicon that is already loaded, so it is not fetched again (and does not blink)
                const oldIcon = current.querySelector('img.favicon');
                const newIcon = fresh.querySelector('img.favicon');
                if (oldIcon && newIcon && newIcon.getAttribute('data-src') && oldIcon.getAttribute('src') && !oldIcon.getAttribute('src').startsWith('data:')) {
                    newIcon.setAttribute('src', oldIcon.getAttribute('src'));
                    newIcon.classList.remove('lazy-favicon');
                }
                current.replaceWith(fresh);
                // Pinned or unpinned just now: it goes to where the pinned ones end (they are first in the
                // list, see Watch.is_pinned), so the page shows it without a reload. Its exact place by the
                // column the list is sorted on comes with the next load.
                if (current.classList.contains('pinned-first') !== fresh.classList.contains('pinned-first')) {
                    const body = fresh.parentNode;
                    const firstNotPinned = Array.from(body.children).find(function (row) {
                        return row !== fresh && row.matches('tr[data-watch-uuid]:not(.pinned-first)');
                    });
                    body.insertBefore(fresh, firstNotPinned || null);
                }
                if (window.feather) {
                    feather.replace();
                }
                // For whatever sets rows up when the page loads (dates, favicons, the selection)
                document.dispatchEvent(new CustomEvent('cdio:watch-row-replaced', {detail: {row: fresh, uuid: data.uuid}}));
            });

            // The page of one watch (edit, preview, history): whether that watch is being checked right now
            socket.on('watch_update', function (data) {
                const watch = data.watch;
                $('body').toggleClass('checking-now', watch.checking_now && window.location.href.includes(watch.uuid));
            });

        } catch (e) {
            // If Socket.IO fails to initialize, just log it and continue
            console.log('Socket.IO initialization error:', e);
        }
    }
});