// ======================================================
// AETHERY - LOGIN, ACCOUNT AND SETTINGS
// Loaded BEFORE script.js. script.js waits for
// window.aetheryReady, which only finishes after login.
// ======================================================

(() => {

    "use strict";


    // --------------------------------------------------
    // WHERE THE BACKEND LIVES
    // --------------------------------------------------

    // When Flask serves this page (http://127.0.0.1:5000), everything is
    // on one address, which is the most reliable way to keep you logged in.
    // The login cookie is tied to the HOST NAME. "localhost" and
    // "127.0.0.1" are different hosts, so the backend address must use the
    // same host name as the page. Otherwise the cookie is never sent and
    // the login screen appears again after every reload.
    const pageHost = window.location.hostname;
    const isLocalPage = pageHost === "127.0.0.1" || pageHost === "localhost";
    const isHttpPage = window.location.protocol.startsWith("http");

    let BACKEND;

    if (isHttpPage && window.location.port === "5000") {

        // Flask serves this page: one address, most reliable.
        BACKEND = window.location.origin;

    } else if (isHttpPage && isLocalPage) {

        // Page opened from another local server (e.g. Live Server on
        // port 5500): keep the same host name, only change the port.
        BACKEND = `${window.location.protocol}//${pageHost}:5000`;

    } else if (isHttpPage) {

        // Deployed on a real domain: backend is on the same origin.
        BACKEND = window.location.origin;

    } else {

        // file:// pages cannot keep a login cookie. Open
        // http://127.0.0.1:5000 instead of double-clicking index.html.
        BACKEND = "http://127.0.0.1:5000";

        console.warn(
            "Aethery was opened as a file. Logins cannot be remembered " +
            "this way. Open http://127.0.0.1:5000 in your browser instead."
        );

    }

    window.AETHERY_BACKEND = BACKEND;


    // --------------------------------------------------
    // fetch(): ALWAYS SEND THE LOGIN COOKIE TO THE BACKEND
    // --------------------------------------------------

    const nativeFetch = window.fetch.bind(window);

    let sessionExpired = false;

    window.fetch = async (input, init = {}) => {

        const url = typeof input === "string" ? input : input.url;

        const isBackend = url.startsWith(BACKEND);

        const response = await nativeFetch(
            input,
            isBackend ? { ...init, credentials: "include" } : init
        );

        if (
            isBackend &&
            response.status === 401 &&
            !url.includes("/auth/") &&
            window.aetheryUser
        ) {

            sessionExpired = true;

            showAuth("Your session ended. Please log in again.");

        }

        return response;

    };


    // --------------------------------------------------
    // SMALL HELPERS
    // --------------------------------------------------

    const $ = selector => document.querySelector(selector);

    const $$ = selector => Array.from(document.querySelectorAll(selector));


    async function api(path, options = {}) {

        const response = await fetch(`${BACKEND}${path}`, {
            ...options,
            headers: {
                "Content-Type": "application/json",
                ...(options.headers || {})
            }
        });

        let data = {};

        try {
            data = await response.json();
        } catch (error) {
            data = {};
        }

        if (!response.ok) {

            throw new Error(
                data.error || "Something went wrong. Please try again."
            );

        }

        return data;

    }


    function setStatus(element, message, good = true) {

        if (!element) return;

        element.textContent = message || "";

        element.classList.toggle("bad", !good);

    }


    // --------------------------------------------------
    // DEVICE SETTINGS (saved in this browser)
    // --------------------------------------------------

    const LOCAL_KEY = "aethery_device_settings";

    const SIZE_ZOOM = {
        small: 0.9,
        default: 1,
        large: 1.12
    };

    const defaultLocal = {
        uiSize: "default",
        voiceName: "",
        voiceRate: 0.96,
        micLang: "",
        autoRead: false
    };

    function loadLocalSettings() {

        try {

            const saved = JSON.parse(
                localStorage.getItem(LOCAL_KEY) || "{}"
            );

            return { ...defaultLocal, ...saved };

        } catch (error) {

            return { ...defaultLocal };

        }

    }

    window.aetherySettings = loadLocalSettings();

    function saveLocalSettings() {

        try {
            localStorage.setItem(
                LOCAL_KEY,
                JSON.stringify(window.aetherySettings)
            );
        } catch (error) {
            console.error("Unable to save device settings:", error);
        }

    }

    function applyInterfaceSize() {

        const zoom =
            SIZE_ZOOM[window.aetherySettings.uiSize] || 1;

        document.documentElement.style.setProperty(
            "--ui-zoom",
            String(zoom)
        );

        $$("#size-options .settings-seg").forEach(button => {

            button.classList.toggle(
                "active",
                button.dataset.size === window.aetherySettings.uiSize
            );

        });

    }

    applyInterfaceSize();


    // --------------------------------------------------
    // PER-ACCOUNT STORAGE KEYS (used by script.js)
    // --------------------------------------------------

    window.aetheryStorageKeys = () => {

        const id = window.aetheryUser ? window.aetheryUser.id : "guest";

        return {
            chats: `aethery_chats_u${id}`,
            current: `aethery_current_u${id}`
        };

    };

    // Chats saved before accounts existed move to the first account.
    function migrateLegacyChats() {

        try {

            const legacy = localStorage.getItem("bilgeConversations");

            if (!legacy) return;

            const keys = window.aetheryStorageKeys();

            if (!localStorage.getItem(keys.chats)) {

                localStorage.setItem(keys.chats, legacy);

                const current =
                    localStorage.getItem("bilgeCurrentChatId");

                if (current) {
                    localStorage.setItem(keys.current, current);
                }

            }

            localStorage.removeItem("bilgeConversations");
            localStorage.removeItem("bilgeCurrentChatId");

        } catch (error) {

            console.error("Unable to move old chats:", error);

        }

    }


    // --------------------------------------------------
    // LOGIN / SIGN UP SCREEN
    // --------------------------------------------------

    const authScreen = $("#auth-screen");
    const authForm = $("#auth-form");
    const authTitle = $("#auth-title");
    const authSubtitle = $("#auth-subtitle");
    const authError = $("#auth-error");
    const authSubmit = $("#auth-submit");
    const nameField = $("#name-field");
    const nameInput = $("#auth-name");
    const emailInput = $("#auth-email");
    const passwordInput = $("#auth-password");
    const tabLogin = $("#tab-login");
    const tabSignup = $("#tab-signup");

    let mode = "login";

    function setMode(newMode) {

        mode = newMode;

        const signup = mode === "signup";

        tabLogin.classList.toggle("active", !signup);
        tabSignup.classList.toggle("active", signup);

        nameField.hidden = !signup;

        authTitle.textContent = signup
            ? "Create your account"
            : "Welcome back";

        authSubtitle.textContent = signup
            ? "Sign up to save your chats, memories and settings."
            : "Log in to continue to Aethery.";

        authSubmit.textContent = signup ? "Create account" : "Log in";

        passwordInput.autocomplete = signup
            ? "new-password"
            : "current-password";

        showError("");

    }

    function showError(message) {

        authError.hidden = !message;
        authError.textContent = message || "";

    }

    function showAuth(message = "") {

        authScreen.hidden = false;

        document.body.classList.add("auth-open");

        showError(message);

        setTimeout(() => emailInput.focus(), 50);

    }

    function hideAuth() {

        authScreen.hidden = true;

        document.body.classList.remove("auth-open");

        passwordInput.value = "";

    }

    tabLogin.addEventListener("click", () => setMode("login"));
    tabSignup.addEventListener("click", () => setMode("signup"));

    authForm.addEventListener("submit", async event => {

        event.preventDefault();

        showError("");

        const email = emailInput.value.trim();
        const password = passwordInput.value;

        if (!email || !password) {

            showError("Please enter your email and password.");

            return;

        }

        authSubmit.disabled = true;

        try {

            const body = { email, password };

            if (mode === "signup") {
                body.display_name = nameInput.value.trim();
            }

            const data = await api(
                mode === "signup" ? "/auth/signup" : "/auth/login",
                {
                    method: "POST",
                    body: JSON.stringify(body)
                }
            );

            // A different person may be logging in on this browser.
            if (sessionExpired) {
                window.location.reload();
                return;
            }

            window.aetheryUser = data.user;

            if (data.claimed_legacy) {
                migrateLegacyChats();
            }

            onLoggedIn(data.user);

        } catch (error) {

            if (error instanceof TypeError) {

                showError(
                    "Cannot reach Aethery's server. " +
                    "Please check that Flask is running."
                );

            } else {

                showError(error.message);

            }

        } finally {

            authSubmit.disabled = false;

        }

    });


    // --------------------------------------------------
    // AFTER LOGIN
    // --------------------------------------------------

    let resolveReady;

    window.aetheryReady = new Promise(resolve => {
        resolveReady = resolve;
    });

    function onLoggedIn(user) {

        window.aetheryUser = user;

        hideAuth();

        $("#account-box").hidden = false;

        $("#account-avatar").textContent =
            (user.display_name || "?").charAt(0).toUpperCase();

        $("#account-name").textContent = user.display_name;
        $("#account-email").textContent = user.email;

        $("#set-name").value = user.display_name;
        $("#set-email").textContent = user.email;

        $("#answer-style").value =
            user.settings.answer_style || "balanced";

        $("#memory-toggle").checked =
            user.settings.memory_suggestions !== false;

        resolveReady(user);

    }


    // --------------------------------------------------
    // SETTINGS TABS
    // --------------------------------------------------

    $$(".settings-tab").forEach(tab => {

        tab.addEventListener("click", () => {

            $$(".settings-tab").forEach(item =>
                item.classList.toggle("active", item === tab)
            );

            $$(".settings-page").forEach(page => {
                page.hidden = page.dataset.page !== tab.dataset.tab;
            });

        });

    });


    // --------------------------------------------------
    // SETTINGS: ACCOUNT
    // --------------------------------------------------

    $("#save-name-btn").addEventListener("click", async () => {

        const status = $("#profile-status");

        try {

            const data = await api("/account", {
                method: "PUT",
                body: JSON.stringify({
                    display_name: $("#set-name").value
                })
            });

            window.aetheryUser = data.user;

            $("#account-name").textContent = data.user.display_name;
            $("#account-avatar").textContent =
                data.user.display_name.charAt(0).toUpperCase();

            setStatus(status, "Name saved.");

        } catch (error) {

            setStatus(status, error.message, false);

        }

    });

    $("#change-pw-btn").addEventListener("click", async () => {

        const status = $("#password-status");

        try {

            await api("/account/password", {
                method: "POST",
                body: JSON.stringify({
                    current_password: $("#pw-current").value,
                    new_password: $("#pw-new").value
                })
            });

            $("#pw-current").value = "";
            $("#pw-new").value = "";

            setStatus(status, "Password changed.");

        } catch (error) {

            setStatus(status, error.message, false);

        }

    });

    $("#logout-btn").addEventListener("click", async () => {

        try {
            await api("/auth/logout", { method: "POST" });
        } catch (error) {
            console.error("Logout error:", error);
        }

        window.location.reload();

    });


    // --------------------------------------------------
    // SETTINGS: APPEARANCE
    // --------------------------------------------------

    $$("#size-options .settings-seg").forEach(button => {

        button.addEventListener("click", () => {

            window.aetherySettings.uiSize = button.dataset.size;

            saveLocalSettings();

            applyInterfaceSize();

        });

    });


    // --------------------------------------------------
    // SETTINGS: VOICE
    // --------------------------------------------------

    const voiceSelect = $("#voice-select");
    const rateInput = $("#voice-rate");
    const rateLabel = $("#voice-rate-value");

    function fillVoiceList() {

        if (!("speechSynthesis" in window)) {

            voiceSelect.innerHTML =
                "<option>Your browser cannot read text aloud</option>";

            voiceSelect.disabled = true;

            return;

        }

        const voices = window.speechSynthesis.getVoices();

        voiceSelect.innerHTML = "";

        const automatic = document.createElement("option");
        automatic.value = "";
        automatic.textContent = "Automatic (most natural available)";
        voiceSelect.appendChild(automatic);

        voices
            .slice()
            .sort((a, b) => a.name.localeCompare(b.name))
            .forEach(voice => {

                const option = document.createElement("option");

                option.value = voice.name;
                option.textContent = `${voice.name} (${voice.lang})`;

                voiceSelect.appendChild(option);

            });

        voiceSelect.value = window.aetherySettings.voiceName || "";

    }

    if ("speechSynthesis" in window) {

        fillVoiceList();

        window.speechSynthesis.addEventListener(
            "voiceschanged",
            fillVoiceList
        );

    }

    voiceSelect.addEventListener("change", () => {

        window.aetherySettings.voiceName = voiceSelect.value;

        saveLocalSettings();

    });

    rateInput.value = window.aetherySettings.voiceRate;
    rateLabel.textContent = Number(rateInput.value).toFixed(2);

    rateInput.addEventListener("input", () => {

        window.aetherySettings.voiceRate = Number(rateInput.value);

        rateLabel.textContent = Number(rateInput.value).toFixed(2);

        saveLocalSettings();

    });

    $("#auto-read").checked = window.aetherySettings.autoRead;

    $("#auto-read").addEventListener("change", event => {

        window.aetherySettings.autoRead = event.target.checked;

        saveLocalSettings();

    });

    $("#mic-language").value = window.aetherySettings.micLang;

    $("#mic-language").addEventListener("change", event => {

        window.aetherySettings.micLang = event.target.value;

        saveLocalSettings();

    });

    $("#test-voice-btn").addEventListener("click", () => {

        if (typeof window.aetheryTestVoice === "function") {
            window.aetheryTestVoice();
        }

    });


    // --------------------------------------------------
    // SETTINGS: AI AND MEMORY (saved on the server)
    // --------------------------------------------------

    async function saveServerSetting(change) {

        const status = $("#ai-status");

        try {

            const data = await api("/settings", {
                method: "PUT",
                body: JSON.stringify(change)
            });

            window.aetheryUser.settings = data.settings;

            setStatus(status, "Saved.");

        } catch (error) {

            setStatus(status, error.message, false);

        }

    }

    $("#answer-style").addEventListener("change", event => {
        saveServerSetting({ answer_style: event.target.value });
    });

    $("#memory-toggle").addEventListener("change", event => {
        saveServerSetting({ memory_suggestions: event.target.checked });
    });

    $("#open-memory-btn").addEventListener("click", () => {

        const memoryButton = $("#memory");

        if (memoryButton) memoryButton.click();

    });

    $("#clear-memory-btn").addEventListener("click", async () => {

        if (!confirm("Delete ALL saved memories? This cannot be undone.")) {
            return;
        }

        const status = $("#ai-status");

        try {

            await api("/memories", { method: "DELETE" });

            setStatus(status, "All memories deleted.");

        } catch (error) {

            setStatus(status, error.message, false);

        }

    });


    // --------------------------------------------------
    // SETTINGS: DATA
    // --------------------------------------------------

    $("#export-btn").addEventListener("click", async () => {

        const status = $("#data-status");

        try {

            const data = await api("/account/export");

            let browserChats = [];

            try {

                browserChats = JSON.parse(
                    localStorage.getItem(
                        window.aetheryStorageKeys().chats
                    ) || "[]"
                );

            } catch (error) {

                browserChats = [];

            }

            const file = new Blob(
                [JSON.stringify({
                    exported_at: new Date().toISOString(),
                    server: data.data,
                    chats_in_this_browser: browserChats
                }, null, 2)],
                { type: "application/json" }
            );

            const link = document.createElement("a");

            link.href = URL.createObjectURL(file);
            link.download = "aethery-data.json";

            document.body.appendChild(link);
            link.click();
            link.remove();

            URL.revokeObjectURL(link.href);

            setStatus(status, "Your data was downloaded.");

        } catch (error) {

            setStatus(status, error.message, false);

        }

    });

    $("#delete-chats-btn").addEventListener("click", async () => {

        const status = $("#data-status");

        if (typeof window.deleteSavedChats !== "function") return;

        await window.deleteSavedChats();

        try {
            await api("/conversations", { method: "DELETE" });
        } catch (error) {
            console.error("Delete chats error:", error);
        }

        setStatus(status, "Chats deleted.");

    });

    $("#delete-account-btn").addEventListener("click", async () => {

        const status = $("#delete-status");

        const password = $("#delete-password").value;

        if (!password) {

            setStatus(status, "Enter your password first.", false);

            return;

        }

        if (!confirm(
            "Delete your account and everything in it? " +
            "This cannot be undone."
        )) {
            return;
        }

        try {

            await api("/account", {
                method: "DELETE",
                body: JSON.stringify({ password })
            });

            const keys = window.aetheryStorageKeys();

            localStorage.removeItem(keys.chats);
            localStorage.removeItem(keys.current);

            window.location.reload();

        } catch (error) {

            setStatus(status, error.message, false);

        }

    });


    // --------------------------------------------------
    // START: ARE WE ALREADY LOGGED IN?
    // --------------------------------------------------

    (async () => {

        // The server can be briefly unavailable (for example while Flask's
        // debug reloader restarts it). Retry a few times before giving up,
        // and show the login screen ONLY when the server really answered
        // "not logged in".
        const ATTEMPTS = 4;

        for (let attempt = 1; attempt <= ATTEMPTS; attempt++) {

            try {

                const response = await fetch(`${BACKEND}/auth/me`, {
                    cache: "no-store"
                });

                const data = await response.json();

                if (data.authenticated) {

                    onLoggedIn(data.user);

                    return;

                }

                showAuth();

                return;

            } catch (error) {

                if (attempt < ATTEMPTS) {

                    await new Promise(resolve =>
                        setTimeout(resolve, 700 * attempt)
                    );

                }

            }

        }

        showAuth(
            "Cannot reach Aethery's server. " +
            "Please check that Flask is running."
        );

    })();

})();
