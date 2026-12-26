(() => {
    const themeKey = "lucas_theme";
    const root = document.documentElement;
    const toggleButtons = document.querySelectorAll("[data-theme-toggle]");
    const themeButtons = document.querySelectorAll("[data-set-theme]");
    const menuToggle = document.querySelector("[data-mobile-menu-toggle]");
    const mobileMenu = document.querySelector("[data-mobile-menu]");

    function closeMenu(restoreFocus = false) {
        if (!menuToggle || !mobileMenu) {
            return;
        }
        mobileMenu.hidden = true;
        menuToggle.setAttribute("aria-expanded", "false");
        menuToggle.setAttribute("aria-label", "Open menu");
        if (restoreFocus) {
            menuToggle.focus();
        }
    }

    if (menuToggle && mobileMenu) {
        menuToggle.addEventListener("click", () => {
            const isOpening = mobileMenu.hidden;
            mobileMenu.hidden = !isOpening;
            menuToggle.setAttribute("aria-expanded", String(isOpening));
            menuToggle.setAttribute("aria-label", isOpening ? "Close menu" : "Open menu");
            if (isOpening) {
                mobileMenu.querySelector("a")?.focus();
            }
        });

        mobileMenu.querySelectorAll("a").forEach((link) => {
            link.addEventListener("click", () => closeMenu());
        });

        document.addEventListener("keydown", (event) => {
            if (event.key === "Escape" && !mobileMenu.hidden) {
                closeMenu(true);
            }
        });

        document.addEventListener("click", (event) => {
            if (
                !mobileMenu.hidden
                && !mobileMenu.contains(event.target)
                && !menuToggle.contains(event.target)
            ) {
                closeMenu();
            }
        });
    }

    function currentTheme() {
        return root.dataset.theme === "dark" ? "dark" : "light";
    }

    function applyTheme(theme, save = true) {
        const selectedTheme = theme === "dark" ? "dark" : "light";
        root.dataset.theme = selectedTheme;
        document.body.classList.toggle("light", selectedTheme === "light");
        document.body.classList.toggle("dark", selectedTheme === "dark");

        if (save) {
            try {
                localStorage.setItem(themeKey, selectedTheme);
            } catch (error) {
                const status = document.querySelector("[data-theme-status]");
                if (status) {
                    status.textContent = "Your browser could not save this preference.";
                }
            }
        }

        toggleButtons.forEach((button) => {
            const label = selectedTheme === "dark" ? "Light mode" : "Dark mode";
            const buttonLabel = button.querySelector(".chat-theme-label");
            if (buttonLabel) {
                buttonLabel.textContent = label;
            } else {
                button.textContent = label;
            }
            const buttonIcon = button.querySelector(".material-symbols-rounded");
            if (buttonIcon) {
                buttonIcon.textContent = selectedTheme === "dark" ? "light_mode" : "dark_mode";
            }
            button.setAttribute("aria-label", `Switch to ${selectedTheme === "dark" ? "light" : "dark"} mode`);
            button.setAttribute("aria-pressed", String(selectedTheme === "dark"));
        });

        const chatThemeSelect = document.querySelector("#themeSelect");
        if (chatThemeSelect) {
            chatThemeSelect.value = selectedTheme;
        }

        themeButtons.forEach((button) => {
            const isSelected = button.dataset.setTheme === selectedTheme;
            button.classList.toggle("selected", isSelected);
            button.setAttribute("aria-pressed", String(isSelected));
        });
    }

    toggleButtons.forEach((button) => {
        button.addEventListener("click", () => {
            applyTheme(currentTheme() === "dark" ? "light" : "dark");
        });
    });

    themeButtons.forEach((button) => {
        button.addEventListener("click", () => {
            applyTheme(button.dataset.setTheme);
            const status = document.querySelector("[data-theme-status]");
            if (status) {
                status.textContent = `${button.dataset.setTheme === "dark" ? "Dark" : "Light"} mode selected and saved on this device.`;
            }
        });
    });

    applyTheme(currentTheme(), false);
})();
