// Hamburger menu toggle functionality
(function() {
  'use strict';

  document.addEventListener('DOMContentLoaded', function() {
    const hamburgerToggle = document.getElementById('hamburger-toggle');
    const mobileMenuDrawer = document.getElementById('mobile-menu-drawer');
    const mobileMenuOverlay = document.getElementById('mobile-menu-overlay');

    if (!hamburgerToggle || !mobileMenuDrawer || !mobileMenuOverlay) {
      return;
    }

    // The drawer exists up to this width, the same as $desktop-wide-breakpoint in scss/_settings.scss
    const DRAWER_MAX_WIDTH = 980;

    hamburgerToggle.setAttribute('aria-controls', 'mobile-menu-drawer');
    hamburgerToggle.setAttribute('aria-expanded', 'false');

    function openMenu() {
      hamburgerToggle.setAttribute('aria-expanded', 'true');
      hamburgerToggle.classList.add('active');
      mobileMenuDrawer.inert = false;
      mobileMenuDrawer.classList.add('active');
      mobileMenuOverlay.classList.add('active');
      document.body.style.overflow = 'hidden';
    }

    function closeMenu() {
      hamburgerToggle.setAttribute('aria-expanded', 'false');
      hamburgerToggle.classList.remove('active');
      if (mobileMenuDrawer.contains(document.activeElement)) {
        hamburgerToggle.focus();
      }
      mobileMenuDrawer.inert = true;
      mobileMenuDrawer.classList.remove('active');
      mobileMenuOverlay.classList.remove('active');
      document.body.style.overflow = '';
    }

    function toggleMenu() {
      if (mobileMenuDrawer.classList.contains('active')) {
        closeMenu();
      } else {
        openMenu();
      }
    }

    // Toggle menu on hamburger click
    hamburgerToggle.addEventListener('click', function(e) {
      e.stopPropagation();
      toggleMenu();
    });

    // Close menu when clicking overlay
    mobileMenuOverlay.addEventListener('click', closeMenu);

    // Close menu when clicking a menu item, or Search: its dialog opens under the drawer otherwise
    const menuItems = mobileMenuDrawer.querySelectorAll('.mobile-menu-items a, .js-open-search-modal');
    menuItems.forEach(function(item) {
      item.addEventListener('click', closeMenu);
    });

    // Close menu on escape key
    document.addEventListener('keydown', function(e) {
      if (e.key === 'Escape' && mobileMenuDrawer.classList.contains('active')) {
        closeMenu();
      }
    });

    // Close menu when window is resized above mobile breakpoint
    let resizeTimer;
    window.addEventListener('resize', function() {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(function() {
        if (window.innerWidth > DRAWER_MAX_WIDTH && mobileMenuDrawer.classList.contains('active')) {
          closeMenu();
        }
      }, 250);
    });
  });
})();
