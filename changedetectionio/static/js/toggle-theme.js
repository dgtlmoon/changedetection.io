/**
 * @file
 * Toggles theme between light and dark mode.
 */
$(document).ready(function () {

    $(".toggle-light-mode").on("click", function () {
        // "auto" (no cookie yet) follows the device setting, so flip whatever is currently shown
        const state = $("html").attr("data-darkmode");
        const isDark = state === "true" ||
            (state === "auto" && window.matchMedia("(prefers-color-scheme: dark)").matches);
        $("html").attr("data-darkmode", !isDark);
        setCookieValue(!isDark);
    });

    // AI mode toggle — persisted in localStorage
    (function initAiMode() {
        const enabled = localStorage.getItem('ai-mode') === 'true';
        $("html").attr("data-ai-mode", enabled ? "true" : "false");
    })();

    $(".toggle-ai-mode").on("click", function () {
        if ($(this).data("llm-configured") !== true && $(this).data("llm-configured") !== "true") {
            document.getElementById("llm-not-configured-modal").showModal();
            return;
        }
        const current = $("html").attr("data-ai-mode") === "true";
        const next = !current;
        $("html").attr("data-ai-mode", next ? "true" : "false");
        localStorage.setItem('ai-mode', next ? 'true' : 'false');
    });

    $("#close-llm-not-configured-modal").on("click", function () {
        document.getElementById("llm-not-configured-modal").close();
    });

    const setCookieValue = (value) => {
        document.cookie = `css_dark_mode=${value};max-age=31536000;path=/`
    }

    // Search input box behaviour
    const toggle_search = document.getElementById("toggle-search");
    const search_q = document.getElementById("search-q");
    if(search_q) {
      window.addEventListener('keydown', function (e) {
        if (e.altKey == true && e.keyCode == 83) {
          search_q.classList.toggle('expanded');
          search_q.focus();
        }
      });

      search_q.onkeydown = (e) => {
        var key = e.keyCode || e.which;
        if (key === 13) {
          document.searchForm.submit();
        }
      };
      toggle_search.onclick = () => {
        // Could be that they want to search something once text is in there
        if (search_q.value.length) {
          document.searchForm.submit();
        } else {
          // If not..
          search_q.classList.toggle('expanded');
          search_q.focus();
        }
      };
    }

    const supportButton = document.querySelector('#heart-us button');
    const supportPanel = document.getElementById('overlay');
    function setSupportOpen(open) {
        supportButton.setAttribute('aria-expanded', String(open));
        supportPanel.classList.toggle('visible', open);
        supportPanel.inert = !open;
        heartpath.style.fill = open ? '#ff0000' : 'var(--color-background)';
    }

    supportButton.addEventListener('click', function () {
        setSupportOpen(supportPanel.inert);
    });
    $('#heart-us, #overlay').on('keydown', function (event) {
        if (event.key === 'Escape' && !supportPanel.inert) {
            setSupportOpen(false);
            supportButton.focus();
        }
    });

    // The header's "Running" dot pulses while something is happening (parts/_top_menu.scss, body.is-working):
    // a request of the page under way, or anything arriving from the server over the realtime connection
    // (realtime.js calls cdioActivity for every message). Kept on for a moment after the last sign of life,
    // or one quick request or message would be a flicker nobody sees; signs that keep coming keep it on.
    var requestOpen = false, workingOff = null;
    window.cdioActivity = function () {
        $('body').addClass('is-working');
        clearTimeout(workingOff);
        workingOff = setTimeout(function () {
            if (!requestOpen) $('body').removeClass('is-working');
        }, 1200);
    };
    $(document).on('ajaxStart', function () {
        requestOpen = true;
        window.cdioActivity();
    }).on('ajaxStop', function () {
        requestOpen = false;
        window.cdioActivity();
    });

});
