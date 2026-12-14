// ======================================================
// AETHERY - COMPLETE CHAT APPLICATION
// ======================================================


// ======================================================
// DOM ELEMENTS
// ======================================================

const messageInput = document.querySelector("#message-input");
const sendButton = document.querySelector("#send-btn");
const inputContainer = document.querySelector(".input-container");

const chatArea = document.querySelector("#chat-area");
const welcomeScreen = document.querySelector("#welcome-screen");
const recentChats = document.querySelector("#recent-chats");
const pinnedChats = document.querySelector("#pinned-chats");

const newChatButton = document.querySelector("#new-chat");

const BACKEND_URL = window.AETHERY_BACKEND || "https://aethery-ai.onrender.com";

const menus = {
    images: {
        button: document.querySelector("#images"),
        panel: document.querySelector("#images-menu")
    },

    schedule: {
        button: document.querySelector("#schedule"),
        panel: document.querySelector("#schedule-menu")
    },

    library: {
        button: document.querySelector("#library"),
        panel: document.querySelector("#library-menu")
    },

    explore: {
        button: document.querySelector("#explore"),
        panel: document.querySelector("#explore-menu")
    },

    memory: {
        button: document.querySelector("#memory"),
        panel: document.querySelector("#memory-menu")
    },

    settings: {
        button: document.querySelector("#settings-btn"),
        panel: document.querySelector("#settings-menu")
    }
};

const aethery = document.getElementById("aethery");



// ======================================================
// APPLICATION STATE
// ======================================================

let conversations = [];
let currentChatId = null;
let currentView = "chat";

const pendingChats = new Set();


// ======================================================
// CHAT ID
// ======================================================

function generateChatId() {

    const highest = conversations.reduce(
        (maximum, chat) =>
            Math.max(maximum, Number(chat.id) || 0),
        0
    );

    return Math.max(Date.now(), highest + 1);

}


// ======================================================
// LOCAL STORAGE
// ======================================================

function saveChats() {

    try {

        const keys = window.aetheryStorageKeys();

        localStorage.setItem(
            keys.chats,
            JSON.stringify(conversations)
        );

        localStorage.setItem(
            keys.current,
            currentChatId === null
                ? ""
                : String(currentChatId)
        );

    } catch (error) {

        console.error("Unable to save conversations:", error);

    }

}


function loadChats() {

    try {

        const keys = window.aetheryStorageKeys();

        const savedChats =
            localStorage.getItem(keys.chats);

        const savedChatId =
            localStorage.getItem(keys.current);

        const parsed = savedChats
            ? JSON.parse(savedChats)
            : [];

        conversations = Array.isArray(parsed)
            ? parsed
            : [];

        conversations = conversations
            .filter(chat => chat && chat.id !== undefined)
            .map(chat => ({
                id: chat.id,
                title: chat.title || "New Chat",
                pinned: Boolean(chat.pinned),
                messages: Array.isArray(chat.messages)
                    ? chat.messages
                    : []
            }));

        const selectedId = Number(savedChatId);

        const exists = conversations.some(
            chat => Number(chat.id) === selectedId
        );

        currentChatId = exists
            ? selectedId
            : conversations.length > 0
                ? conversations[conversations.length - 1].id
                : null;

    } catch (error) {

        console.error("Unable to load conversations:", error);

        conversations = [];
        currentChatId = null;

    }

    renderRecentChats();
    renderMessages();
    setView("chat");

}


// ======================================================
// CHAT MANAGEMENT
// ======================================================

function getCurrentChat() {

    return conversations.find(
        chat => Number(chat.id) === Number(currentChatId)
    );

}


function createNewChat() {

    const newChat = {
        id: generateChatId(),
        title: "New Chat",
        pinned: false,
        messages: []
    };

    conversations.push(newChat);

    currentChatId = newChat.id;

    clearInput();

    renderRecentChats();
    renderMessages();

    setView("chat");

    saveChats();

    focusInput();

    return newChat;

}


function switchChat(chatId) {

    const selectedChat = conversations.find(
        chat => Number(chat.id) === Number(chatId)
    );

    if (!selectedChat) return;

    currentChatId = selectedChat.id;

    renderRecentChats();
    renderMessages();

    setView("chat");

    saveChats();

}


// ======================================================
// VIEW MANAGEMENT
// ======================================================

function setView(view) {

    currentView = view;

    refreshAuxBars();

    Object.entries(menus).forEach(
        ([name, { button, panel }]) => {

            if (!button || !panel) return;

            const active = name === view;

            panel.style.display = active ? "flex" : "none";

            button.classList.toggle("active", active);

        }
    );

    if (view !== "chat") {

        if (welcomeScreen) {
            welcomeScreen.style.display = "none";
        }

        if (chatArea) {
            chatArea.style.display = "none";
        }

        if (inputContainer) {
            inputContainer.style.display = "none";
        }

        return;

    }

    const chat = getCurrentChat();

    const hasMessages = Boolean(
        chat && chat.messages.length > 0
    );

    if (inputContainer) {
        inputContainer.style.display = "block";
    }

    if (welcomeScreen) {
        welcomeScreen.style.display = hasMessages
            ? "none"
            : "flex";
    }

    if (chatArea) {
        chatArea.style.display = hasMessages
            ? "flex"
            : "none";
    }

    scrollToBottom();

}


function toggleMenu(name) {

    setView(
        currentView === name
            ? "chat"
            : name
    );

}


// ======================================================
// MESSAGE STORAGE
// ======================================================

function saveMessage(
    sender,
    text,
    chatId = currentChatId,
    isError = false
) {

    const chat = conversations.find(
        item => Number(item.id) === Number(chatId)
    );

    if (!chat) return null;

    const entry = {
        sender,
        text
    };

    if (isError) {
        entry.isError = true;
    }

    chat.messages.push(entry);

    saveChats();

    return entry;

}


// ======================================================
// HISTORY NORMALIZATION
// ======================================================

function normalizeHistory(messages) {

    const result = [];

    for (const message of messages) {

        const last = result[result.length - 1];

        if (last && last.role === message.role) {

            last.content += "\n\n" + message.content;

        } else {

            result.push({
                role: message.role,
                content: message.content
            });

        }

    }

    while (result.length && result[0].role !== "user") {
        result.shift();
    }

    while (
        result.length &&
        result[result.length - 1].role !== "assistant"
    ) {
        result.pop();
    }

    return result;

}


// ======================================================
// CROSS-CHAT MEMORY
// ======================================================

function getPreviousChatHistory(currentId, limit = 20) {

    const previousMessages = [];

    conversations.forEach(chat => {

        if (Number(chat.id) === Number(currentId)) {
            return;
        }

        if (!Array.isArray(chat.messages)) {
            return;
        }

        chat.messages.forEach(message => {

            if (
                !message.isError &&
                ["user", "assistant"].includes(message.sender) &&
                typeof message.text === "string"
            ) {

                previousMessages.push({
                    role: message.sender,
                    content: message.text
                });

            }

        });

    });

    return normalizeHistory(previousMessages.slice(-limit));

}


// ======================================================
// CURRENT CHAT HISTORY
// ======================================================

function getCurrentChatHistory(chat) {

    if (!chat || !Array.isArray(chat.messages)) {
        return [];
    }

    return chat.messages

        .filter(message =>
            !message.isError &&
            ["user", "assistant"].includes(message.sender) &&
            typeof message.text === "string"
        )

        .map(message => ({
            role: message.sender,
            content: message.text
        }));

}


// ======================================================
// MARKDOWN RENDERING
// ======================================================

let markdownHooksReady = false;

function setupMarkdownHooks() {

    if (markdownHooksReady || typeof DOMPurify === "undefined") return;

    markdownHooksReady = true;

    DOMPurify.addHook("afterSanitizeAttributes", node => {

        // Source links open in a new tab, so the chat stays open.
        if (node.tagName === "A" && node.getAttribute("href")) {
            node.setAttribute("target", "_blank");
            node.setAttribute("rel", "noopener noreferrer");
        }

        if (node.tagName === "IMG") {

            let src = node.getAttribute("src") || "";

            // Images Aethery creates are stored on the backend.
            if (/^\/files\/[0-9a-f]{32}\/view$/.test(src)) {
                src = BACKEND_URL + src;
                node.setAttribute("src", src);
            }

            // Any other image (for example one copied from a web page)
            // is removed, so a page cannot track the reader.
            if (!src.startsWith(BACKEND_URL + "/files/")) {
                node.remove();
                return;
            }

            node.setAttribute("loading", "lazy");
            node.setAttribute("alt", node.getAttribute("alt") || "Generated image");
        }

    });

}


// Adds a numbered list of web sources under a reply that used web search.
function appendSources(text, sources) {

    if (!Array.isArray(sources) || !sources.length) return text;

    const lines = sources
        .slice(0, 8)
        .map((source, index) => {

            const url = String((source && source.url) || "");

            if (!/^https?:\/\//i.test(url)) return null;

            const title = String(source.title || url)
                .replace(/[\[\]\r\n]+/g, " ")
                .trim()
                .slice(0, 90);

            const link = url
                .replace(/\s/g, "%20")
                .replace(/\)/g, "%29");

            const domain = source.domain ? ` (${source.domain})` : "";

            return `${index + 1}. [${title}](${link})${domain}`;

        })
        .filter(Boolean);

    if (!lines.length) return text;

    return `${text}\n\n---\n**Sources**\n\n${lines.join("\n")}`;

}


function renderMarkdown(text) {

    setupMarkdownHooks();

    if (
        typeof marked === "undefined" ||
        typeof DOMPurify === "undefined"
    ) {

        console.warn(
            "Markdown libraries unavailable. Using plain text."
        );

        return null;

    }

    try {

        const html = marked.parse(text, {
            gfm: true,
            breaks: true
        });

        return DOMPurify.sanitize(html);

    } catch (error) {

        console.error("Markdown error:", error);

        return null;

    }

}


// ======================================================
// COPY MESSAGE
// ======================================================

async function copyMessage(text, button) {

    try {

        await navigator.clipboard.writeText(text);

        button.title = "Copied!";
        button.setAttribute("aria-label", "Copied!");

        button.classList.add("copied");

        setTimeout(() => {

            button.title = "Copy response";
            button.setAttribute("aria-label", "Copy response");

            button.classList.remove("copied");

        }, 1500);

    } catch (error) {

        console.error("Unable to copy message:", error);

        button.title = "Copy unavailable in this browser context";

    }

}

// ======================================================
// RETRY / REGENERATE ASSISTANT RESPONSE
// ======================================================

async function retryAssistantResponse(chatId, assistantIndex, button) {

    const chat = conversations.find(
        item => String(item.id) === String(chatId)
    );

    if (!chat || pendingChats.has(String(chatId))) return;

    const assistantMessage = chat.messages[assistantIndex];

    if (
        !assistantMessage ||
        assistantMessage.sender !== "assistant"
    ) {
        return;
    }

    // Find the user message that produced this assistant response.
    let userIndex = assistantIndex - 1;

    while (
        userIndex >= 0 &&
        chat.messages[userIndex].sender !== "user"
    ) {
        userIndex--;
    }

    if (userIndex < 0) return;

    const userMessage = chat.messages[userIndex];

    let history = chat.messages
        .slice(0, userIndex)
        .filter(item =>
            !item.isError &&
            ["user", "assistant"].includes(item.sender) &&
            typeof item.text === "string"
        )
        .map(item => ({
            role: item.sender,
            content: item.text
        }));

    if (userIndex === 0) {
        history = getPreviousChatHistory(chatId, 20);
    }

    pendingChats.add(String(chatId));

    if (button) {
        button.disabled = true;
        button.classList.add("retrying");
        button.title = "Regenerating response...";
        button.setAttribute(
            "aria-label",
            "Regenerating response"
        );
    }

    try {

        const response = await fetch(
            `${BACKEND_URL}/chat`,
            {
                method: "POST",

                headers: {
                    "Content-Type": "application/json"
                },

                body: JSON.stringify({
                    conversation_id: String(chatId),
                    message: userMessage.text,
                    history,
                    regenerate: true,
                    file_ids: (userMessage.attachments || [])
                        .map(file => file.id)
                })
            }
        );

        const data = await readBackendResponse(response);

        assistantMessage.text = appendSources(data.response, data.sources);

        delete assistantMessage.isError;

        saveChats();

        if (
            currentView === "chat" &&
            String(currentChatId) === String(chatId)
        ) {

            renderMessages(chatId);

            scrollToBottom();

        }

    } catch (error) {

        console.error("Aethery retry error:", error);

        if (
            currentView === "chat" &&
            String(currentChatId) === String(chatId)
        ) {

            alert(
                "Aethery couldn't regenerate that response. " +
                "Please check that Flask is running and try again."
            );

        }

    } finally {

        pendingChats.delete(String(chatId));

        if (button && button.isConnected) {

            button.disabled = false;
            button.classList.remove("retrying");
            button.title = "Regenerate response";

            button.setAttribute(
                "aria-label",
                "Regenerate response"
            );

        }

    }

}


// ======================================================
// READ REPLIES ALOUD
// ======================================================

let speakingButton = null;

// Optional: type the exact name of a voice you like, for example
// "Microsoft Aria Online (Natural) - English (United States)".
// Leave it empty to let Aethery choose the most natural voice.
function getPreferredVoiceName() {

    return (
        window.aetherySettings &&
        window.aetherySettings.voiceName
    ) || "";

}


function getVoiceRate() {

    const rate = Number(
        window.aetherySettings && window.aetherySettings.voiceRate
    );

    return rate >= 0.5 && rate <= 2 ? rate : 0.96;

}


function pickBestVoice(language) {

    const voices = window.speechSynthesis.getVoices();

    if (!voices.length) return null;

    const preferredName = getPreferredVoiceName();

    if (preferredName) {

        const chosen = voices.find(
            voice => voice.name === preferredName
        );

        if (chosen) return chosen;

    }

    const wanted = language.toLowerCase();
    const base = wanted.split("-")[0];

    const sameLanguage = voices.filter(
        voice => voice.lang.toLowerCase().startsWith(base)
    );

    const pool = sameLanguage.length ? sameLanguage : voices;

    const score = voice => {

        const name = voice.name.toLowerCase();

        let points = 0;

        if (voice.lang.toLowerCase().replace("_", "-") === wanted) {
            points += 5;
        }

        // Edge's "Natural" voices sound the most human.
        if (name.includes("natural") || name.includes("neural")) {
            points += 100;
        }

        if (name.includes("online")) points += 30;
        if (name.includes("google")) points += 40;

        // Better voices on macOS / iOS.
        if (
            name.includes("premium") ||
            name.includes("enhanced") ||
            name.includes("siri")
        ) {
            points += 40;
        }

        if (!voice.localService) points += 10;

        // Robotic fallback voice on Linux.
        if (name.includes("espeak")) points -= 100;

        return points;

    };

    return pool
        .slice()
        .sort((a, b) => score(b) - score(a))[0];

}


// Some browsers load their voices a moment after the page opens.
if ("speechSynthesis" in window) {

    window.speechSynthesis.getVoices();

    window.speechSynthesis.onvoiceschanged = () => {
        window.speechSynthesis.getVoices();
    };

}


function stripMarkdownForSpeech(text) {

    return text
        .replace(/\n+---\n\*\*Sources\*\*[\s\S]*$/, "")
        .replace(/!\[[^\]]*\]\([^)]*\)/g, "")
        .replace(/```[\s\S]*?```/g, " Code block skipped. ")
        .replace(/`([^`]+)`/g, "$1")
        .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
        .replace(/[*_#>~|]/g, "");

}


function toggleSpeech(text, button) {

    if (!("speechSynthesis" in window)) {
        alert("Your browser cannot read text aloud.");
        return;
    }

    const wasThisOne =
        speakingButton === button &&
        window.speechSynthesis.speaking;

    window.speechSynthesis.cancel();

    if (speakingButton) {
        speakingButton.classList.remove("speaking");
        speakingButton = null;
    }

    // Clicking the same button again just stops the reading.
    if (wasThisOne) return;

    const cleaned = stripMarkdownForSpeech(text);

    // Short pieces avoid a browser bug that cuts off long speech.
    const pieces =
        cleaned.match(/[^.!?\n]+[.!?]*\s*/g) || [cleaned];

    speakingButton = button;

    button.classList.add("speaking");

    const language = navigator.language || "en-US";

    const voice = pickBestVoice(language);

    pieces.forEach((piece, index) => {

        const utterance = new SpeechSynthesisUtterance(piece);

        if (voice) {
            utterance.voice = voice;
            utterance.lang = voice.lang;
        } else {
            utterance.lang = language;
        }

        utterance.rate = getVoiceRate();
        utterance.pitch = 1;

        if (index === pieces.length - 1) {

            const finished = () => {

                button.classList.remove("speaking");

                if (speakingButton === button) {
                    speakingButton = null;
                }

            };

            utterance.onend = finished;
            utterance.onerror = finished;

        }

        window.speechSynthesis.speak(utterance);

    });

}


window.addEventListener("beforeunload", () => {
    window.speechSynthesis.cancel();
});


// Used by the "Test voice" button in Settings.
window.aetheryTestVoice = () => {

    if (!("speechSynthesis" in window)) return;

    window.speechSynthesis.cancel();

    const language = navigator.language || "en-US";

    const utterance = new SpeechSynthesisUtterance(
        "Hello, I'm Aethery. This is how I sound."
    );

    const voice = pickBestVoice(language);

    if (voice) {
        utterance.voice = voice;
        utterance.lang = voice.lang;
    }

    utterance.rate = getVoiceRate();

    window.speechSynthesis.speak(utterance);

};


// ======================================================
// MESSAGE DISPLAY
// ======================================================

function displayMessage(
    sender,
    text,
    isError = false,
    shouldScroll = true,
    messageIndex = null
) {

    const message = document.createElement("div");

    message.classList.add("message", sender);

    if (isError) {
        message.classList.add("error");
    }

    const content = document.createElement("div");

    content.className = "message-content";

    if (sender === "assistant" && !isError) {

        const formatted = renderMarkdown(text);

        content.innerHTML = formatted !== null
            ? formatted
            : "";

        if (formatted === null) {
            content.textContent = text;
        }

    } else {

        content.textContent = text;

    }

    message.appendChild(content);


    // Add copy and retry actions to assistant messages.
    if (sender === "assistant") {

        const actions = document.createElement("div");

        actions.className = "message-actions";


        // COPY BUTTON

        const copyButton = document.createElement("button");

        copyButton.type = "button";
        copyButton.className =
            "message-action-btn copy-btn";

        copyButton.title = "Copy response";

        copyButton.setAttribute(
            "aria-label",
            "Copy response"
        );

        const copyIcon = document.createElement("img");

        copyIcon.src = "copy.png";
        copyIcon.alt = "";

        copyButton.appendChild(copyIcon);

        copyButton.addEventListener("click", () => {
            copyMessage(text, copyButton);
        });


        // RETRY BUTTON

        const retryButton = document.createElement("button");

        retryButton.type = "button";
        retryButton.className =
            "message-action-btn retry-btn";

        retryButton.title = "Regenerate response";

        retryButton.setAttribute(
            "aria-label",
            "Regenerate response"
        );

        const retryIcon = document.createElement("img");

        retryIcon.src = "retry.png";
        retryIcon.alt = "";

        retryButton.appendChild(retryIcon);

        const chatIdForMessage = currentChatId;

        retryButton.addEventListener("click", () => {

            if (
                messageIndex === null ||
                messageIndex < 0
            ) {
                return;
            }

            retryAssistantResponse(
                chatIdForMessage,
                messageIndex,
                retryButton
            );

        });

        // SPEAK BUTTON

        const speakButton = document.createElement("button");

        speakButton.type = "button";
        speakButton.className =
            "message-action-btn speak-btn";

        speakButton.title = "Read aloud";

        speakButton.setAttribute(
            "aria-label",
            "Read aloud"
        );

        const speakIcon = document.createElement("img");

        speakIcon.src = "speaker.png";
        speakIcon.alt = "";

        speakButton.appendChild(speakIcon);

        speakButton.addEventListener("click", () => {
            toggleSpeech(text, speakButton);
        });

        actions.append(copyButton, retryButton, speakButton);

        message.appendChild(actions);

    }

    chatArea.appendChild(message);

    if (shouldScroll) {
        scrollToBottom();
    }

    return message;

}


function displayUserMessage(text) {

    return displayMessage("user", text);

}


function displayBotMessage(text, isError = false) {

    return displayMessage(
        "assistant",
        text,
        isError
    );

}


// ======================================================
// RENDER CHAT
// ======================================================

function renderMessages(chatId = currentChatId) {

    if (!chatArea) return;

    chatArea.innerHTML = "";

    const chat = conversations.find(
        item => Number(item.id) === Number(chatId)
    );

    if (!chat) return;

    chat.messages.forEach((message, index) => {

        const element = displayMessage(
            message.sender,
            message.text,
            Boolean(message.isError),
            false,
            index
        );

        if (message.attachments) {
            appendAttachmentChips(element, message.attachments);
        }

    });

    scrollToBottom();

}


// ======================================================
// SCROLL
// ======================================================

function scrollToBottom() {

    if (!chatArea) return;

    requestAnimationFrame(() => {

        chatArea.scrollTop = chatArea.scrollHeight;

    });

}


// ======================================================
// TYPING INDICATOR
// ======================================================

function showTypingIndicator() {

    const indicator = document.createElement("div");

    indicator.className =
        "message assistant typing-indicator";

    indicator.textContent = "Aethery is thinking...";

    chatArea.appendChild(indicator);

    scrollToBottom();

    return indicator;

}


function hideTypingIndicator(indicator) {

    if (indicator && indicator.parentElement) {
        indicator.remove();
    }

}


// ======================================================
// TEXTAREA
// ======================================================

function autoResizeTextarea() {

    if (!messageInput) return;

    messageInput.style.height = "auto";

    messageInput.style.height =
        Math.min(messageInput.scrollHeight + 2, 180) + "px";

}


function clearInput() {

    if (!messageInput) return;

    messageInput.value = "";

    messageInput.style.height = "auto";

}


function focusInput() {

    if (messageInput) {
        messageInput.focus();
    }

}


function populateInput(text) {

    if (currentView !== "chat") {
        setView("chat");
    }

    messageInput.value = text;

    autoResizeTextarea();

    focusInput();

    messageInput.setSelectionRange(
        text.length,
        text.length
    );

}


// ======================================================
// RECENT CHATS
// ======================================================

function createIconButton(className, iconSrc, label) {

    const button = document.createElement("button");

    button.type = "button";
    button.className = `chat-icon-button ${className}`;
    button.title = label;

    button.setAttribute("aria-label", label);

    const icon = document.createElement("img");

    icon.src = iconSrc;
    icon.alt = "";

    button.appendChild(icon);

    return button;

}


function createChatItem(chat) {

    const item = document.createElement("div");

    item.className = "recent-chat-item";

    if (Number(chat.id) === Number(currentChatId)) {
        item.classList.add("active");
    }


    // CHAT TITLE BUTTON

    const chatButton = document.createElement("button");

    chatButton.type = "button";
    chatButton.className = "recent-chat-button";

    chatButton.textContent = chat.title || "New Chat";
    chatButton.title = chat.title || "New Chat";

    chatButton.addEventListener("click", () => {
        switchChat(chat.id);
    });


    // ACTION BUTTONS

    const actions = document.createElement("div");

    actions.className = "chat-actions";


    // PIN BUTTON

    const pinButton = createIconButton(
        "pin-chat-button",
        "pin.png",
        chat.pinned ? "Unpin chat" : "Pin chat"
    );

    pinButton.classList.toggle("is-pinned", Boolean(chat.pinned));

    pinButton.setAttribute(
        "aria-pressed",
        String(Boolean(chat.pinned))
    );

    pinButton.addEventListener("click", event => {

        event.stopPropagation();

        togglePinChat(chat.id);

    });


    // MORE BUTTON

    const moreButton = createIconButton(
        "more-chat-button",
        "more.png",
        "More options"
    );

    moreButton.setAttribute("aria-haspopup", "menu");
    moreButton.setAttribute("aria-expanded", "false");

    moreButton.addEventListener("click", event => {

        event.stopPropagation();

        openMoreMenu(chat.id, moreButton);

    });


    // DELETE (CROSS) BUTTON

    const deleteButton = createIconButton(
        "delete-chat-button",
        "cross.png",
        "Delete chat"
    );

    deleteButton.setAttribute(
        "aria-label",
        "Delete conversation"
    );

    deleteButton.addEventListener("click", event => {

        event.stopPropagation();

        deleteChat(chat.id);

    });

    actions.append(pinButton, moreButton, deleteButton);

    item.append(chatButton, actions);

    return item;

}


function renderRecentChats() {

    closeMoreMenu();

    if (recentChats) recentChats.innerHTML = "";
    if (pinnedChats) pinnedChats.innerHTML = "";

    if (!recentChats) return;

    conversations.slice().reverse().forEach(chat => {

        const target =
            chat.pinned && pinnedChats
                ? pinnedChats
                : recentChats;

        target.appendChild(createChatItem(chat));

    });

}


// ======================================================
// PIN, RENAME, EXPORT AND CLEAR
// ======================================================

function togglePinChat(chatId) {

    const chat = conversations.find(
        item => Number(item.id) === Number(chatId)
    );

    if (!chat) return;

    chat.pinned = !chat.pinned;

    renderRecentChats();

    saveChats();

}


function renameChat(chatId) {

    const chat = conversations.find(
        item => Number(item.id) === Number(chatId)
    );

    if (!chat) return;

    const entered = prompt(
        "Rename this conversation:",
        chat.title || "New Chat"
    );

    if (entered === null) return;

    const newTitle = entered.trim().slice(0, 60);

    if (!newTitle) return;

    chat.title = newTitle;

    renderRecentChats();

    saveChats();

}


function exportChat(chatId) {

    const chat = conversations.find(
        item => Number(item.id) === Number(chatId)
    );

    if (!chat) return;

    if (chat.messages.length === 0) {

        alert("This conversation has no messages to export.");

        return;

    }

    const lines = chat.messages.map(message =>
        `${message.sender === "user" ? "You" : "Aethery"}:\n${message.text}`
    );

    const content =
        `${chat.title || "Conversation"}\n\n` +
        lines.join("\n\n");

    const blob = new Blob(
        [content],
        { type: "text/plain;charset=utf-8" }
    );

    const url = URL.createObjectURL(blob);

    const link = document.createElement("a");

    const safeName = (chat.title || "conversation")
        .replace(/[\\/:*?"<>|]+/g, "")
        .trim() || "conversation";

    link.href = url;
    link.download = `${safeName}.txt`;

    document.body.appendChild(link);
    link.click();
    link.remove();

    URL.revokeObjectURL(url);

}


function clearChatMessages(chatId) {

    const chat = conversations.find(
        item => Number(item.id) === Number(chatId)
    );

    if (!chat) return;

    if (pendingChats.has(String(chatId))) {

        alert("Please wait for the current response to finish.");

        return;

    }

    const confirmed = confirm(
        "Clear all messages in this conversation?"
    );

    if (!confirmed) return;

    chat.messages = [];
    chat.title = "New Chat";

    deleteBackendConversation(chatId);

    renderRecentChats();

    renderMessages();

    setView(currentView);

    saveChats();

}


// ======================================================
// "MORE" MENU
// ======================================================

let openMenuState = null;


function closeMoreMenu() {

    if (!openMenuState) return;

    openMenuState.menu.remove();

    openMenuState.button.setAttribute("aria-expanded", "false");

    openMenuState = null;

}


function openMoreMenu(chatId, button) {

    const sameButton =
        openMenuState && openMenuState.button === button;

    closeMoreMenu();

    if (sameButton) return;

    const menu = document.createElement("div");

    menu.className = "chat-more-menu";

    menu.setAttribute("role", "menu");

    const entries = [
        ["Rename", () => renameChat(chatId)],
        ["Export as text", () => exportChat(chatId)],
        ["Clear messages", () => clearChatMessages(chatId)]
    ];

    entries.forEach(([label, handler]) => {

        const entry = document.createElement("button");

        entry.type = "button";
        entry.className = "chat-menu-item";
        entry.setAttribute("role", "menuitem");
        entry.textContent = label;

        entry.addEventListener("click", event => {

            event.stopPropagation();

            closeMoreMenu();

            handler();

        });

        menu.appendChild(entry);

    });

    // Fixed positioning keeps the menu from being clipped
    // by the scrollable sidebar.

    const rect = button.getBoundingClientRect();

    menu.style.position = "fixed";
    menu.style.top = `${rect.bottom + 5}px`;
    menu.style.right = `${window.innerWidth - rect.right}px`;

    document.body.appendChild(menu);

    const menuRect = menu.getBoundingClientRect();

    if (menuRect.bottom > window.innerHeight - 8) {

        menu.style.top =
            `${Math.max(8, rect.top - menuRect.height - 5)}px`;

    }

    button.setAttribute("aria-expanded", "true");

    openMenuState = { menu, button };

    const firstItem = menu.querySelector(".chat-menu-item");

    if (firstItem) firstItem.focus();

}


document.addEventListener("click", event => {

    if (!openMenuState) return;

    if (
        openMenuState.menu.contains(event.target) ||
        openMenuState.button.contains(event.target)
    ) {
        return;
    }

    closeMoreMenu();

});

document.addEventListener("keydown", event => {

    if (event.key === "Escape" && openMenuState) {

        const trigger = openMenuState.button;

        closeMoreMenu();

        trigger.focus();

    }

});

window.addEventListener("resize", closeMoreMenu);


// ======================================================
// DELETE CONVERSATION
// ======================================================

async function deleteBackendConversation(chatId) {

    try {

        const response = await fetch(
            `${BACKEND_URL}/conversations/${encodeURIComponent(chatId)}`,
            {
                method: "DELETE"
            }
        );

        if (!response.ok) {

            throw new Error(
                `Backend deletion failed: ${response.status}`
            );

        }

    } catch (error) {

        console.error(
            "Unable to delete backend conversation:",
            error
        );

    }

}


function deleteChat(chatId) {

    const chat = conversations.find(
        item => Number(item.id) === Number(chatId)
    );

    if (!chat) return;

    const confirmed = confirm(
        "Are you sure you want to delete this conversation?"
    );

    if (!confirmed) return;

    deleteBackendConversation(chatId);

    conversations = conversations.filter(
        item => Number(item.id) !== Number(chatId)
    );

    pendingChats.delete(String(chatId));

    if (Number(currentChatId) === Number(chatId)) {

        currentChatId = conversations.length > 0
            ? conversations[conversations.length - 1].id
            : null;

    }

    renderRecentChats();

    renderMessages();

    setView(currentView);

    saveChats();

}


// ======================================================
// SUGGESTION CARDS
// ======================================================

function wireCards(selector, buildPrompt) {

    document.querySelectorAll(selector).forEach(button => {

        button.addEventListener("click", () => {

            const category = button.textContent.trim();

            populateInput(buildPrompt(category));

        });

    });

}


wireCards(
    ".welcome-screen .suggestion-card",
    text => text
);


wireCards(
    ".images-suggestions .suggestion-card",
    category => category === "Other"
        ? "Create an image of "
        : `Create an image in the ${category} style.`
);


wireCards(
    ".schedule-suggestions .suggestion-card",
    category => category === "Other"
        ? "I want you to schedule this task: "
        : `Schedule a task for me: ${category}.`
);


wireCards(
    ".library-suggestions .suggestion-card",
    category => `Show me what's in my library under "${category}".`
);


wireCards(
    ".explore-suggestions .suggestion-card",
    category => category === "Other"
        ? "I want to explore "
        : `I want to explore ${category}.`
);

// ======================================================
// BACKEND RESPONSE HANDLING
// ======================================================

async function readBackendResponse(response) {

    const responseText = await response.text();

    let data;

    try {

        data = JSON.parse(responseText);

    } catch (error) {

        throw new Error(
            "Aethery's server returned an invalid response."
        );

    }

    if (!response.ok) {

        throw new Error(
            data.error ||
            `Server error: ${response.status}`
        );

    }

    if (
        !data ||
        typeof data.response !== "string" ||
        !data.response.trim()
    ) {

        throw new Error(
            "The backend did not return an AI response."
        );

    }

    return data;

}


// ======================================================
// ATTACHMENTS FOR THE NEXT MESSAGE
// ======================================================

let pendingAttachments = [];

const attachmentBar = document.createElement("div");
attachmentBar.id = "attachment-bar";
attachmentBar.setAttribute("aria-live", "polite");

const memoryBar = document.createElement("div");
memoryBar.id = "memory-suggestion-bar";
memoryBar.setAttribute("aria-live", "polite");

if (inputContainer && inputContainer.parentElement) {

    inputContainer.parentElement.insertBefore(
        memoryBar,
        inputContainer
    );

    inputContainer.parentElement.insertBefore(
        attachmentBar,
        inputContainer
    );

}


function refreshAuxBars() {

    const inChat = currentView === "chat";

    attachmentBar.style.display =
        inChat && pendingAttachments.length ? "flex" : "none";

    memoryBar.style.display =
        inChat && memoryBar.childElementCount ? "flex" : "none";

}


function renderAttachmentChips() {

    attachmentBar.innerHTML = "";

    pendingAttachments.forEach((file, index) => {

        const chip = document.createElement("span");
        chip.className = "attachment-chip";

        const label = document.createElement("span");
        label.textContent = "\uD83D\uDCCE " + file.name;

        const remove = document.createElement("button");
        remove.type = "button";
        remove.textContent = "\u00D7";
        remove.title = "Remove attachment";
        remove.setAttribute("aria-label", "Remove " + file.name);

        remove.addEventListener("click", () => {

            pendingAttachments.splice(index, 1);

            renderAttachmentChips();

        });

        chip.append(label, remove);
        attachmentBar.appendChild(chip);

    });

    refreshAuxBars();

}


function clearPendingAttachments() {

    pendingAttachments = [];

    renderAttachmentChips();

}


function appendAttachmentChips(messageElement, attachments) {

    if (!messageElement || !Array.isArray(attachments)) return;

    const list = document.createElement("div");
    list.className = "message-attachments";

    attachments.forEach(file => {

        const chip = document.createElement("span");
        chip.className = "attachment-chip static";
        chip.textContent = "\uD83D\uDCCE " + file.name;

        list.appendChild(chip);

    });

    messageElement.appendChild(list);

}


async function attachFilesToChat(fileList) {

    const files = Array.from(fileList || []);

    if (!files.length) return;

    if (pendingAttachments.length + files.length > 10) {

        alert("You can attach a maximum of 10 files per message.");

        if (attachmentInput) attachmentInput.value = "";

        return;

    }

    const formData = new FormData();

    files.forEach(file => {

        formData.append("files", file);
        formData.append("relative_paths", file.name);

    });

    if (addButton) addButton.disabled = true;

    try {

        const response = await fetch(
            `${BACKEND_URL}/files/upload`,
            {
                method: "POST",
                body: formData
            }
        );

        const data = await handleFileApiResponse(response);

        data.files.forEach(file => {

            pendingAttachments.push({
                id: file.id,
                name: file.original_name || file.name
            });

        });

        renderAttachmentChips();

        focusInput();

    } catch (error) {

        console.error("Aethery attachment error:", error);

        alert(`Could not attach the file: ${error.message}`);

    } finally {

        if (addButton) addButton.disabled = false;

        if (attachmentInput) attachmentInput.value = "";

    }

}


// ======================================================
// MEMORY SUGGESTIONS (THE USER ALWAYS DECIDES)
// ======================================================

async function reviewMemorySuggestion(suggestionId, action) {

    const response = await fetch(
        `${BACKEND_URL}/memory/suggestions/` +
        `${encodeURIComponent(suggestionId)}/${action}`,
        { method: "POST" }
    );

    if (!response.ok) {
        throw new Error("The server could not update the suggestion.");
    }

}


function buildSuggestionCard(suggestion, onDone) {

    const card = document.createElement("div");
    card.className = "memory-suggestion";

    const text = document.createElement("span");
    text.className = "memory-suggestion-text";
    text.textContent = "Remember this? " + suggestion.content;

    const save = document.createElement("button");
    save.type = "button";
    save.className = "memory-btn primary";
    save.textContent = "Save";

    const dismiss = document.createElement("button");
    dismiss.type = "button";
    dismiss.className = "memory-btn";
    dismiss.textContent = "No thanks";

    const handle = action => async () => {

        save.disabled = true;
        dismiss.disabled = true;

        try {

            await reviewMemorySuggestion(suggestion.id, action);

            card.remove();

            refreshAuxBars();

            if (typeof onDone === "function") onDone();

        } catch (error) {

            console.error("Aethery memory error:", error);

            save.disabled = false;
            dismiss.disabled = false;

        }

    };

    save.addEventListener("click", handle("approve"));
    dismiss.addEventListener("click", handle("reject"));

    card.append(text, save, dismiss);

    return card;

}


function showMemorySuggestions(suggestions) {

    if (!Array.isArray(suggestions)) return;

    suggestions.forEach(suggestion => {

        memoryBar.appendChild(
            buildSuggestionCard(suggestion)
        );

    });

    refreshAuxBars();

}


// ======================================================
// MEMORY PANEL (SIDEBAR > MEMORY)
// ======================================================

const memoryListElement = document.querySelector("#memory-list");
const memoryPendingElement = document.querySelector("#memory-pending");
const memoryInput = document.querySelector("#memory-input");
const memoryAddButton = document.querySelector("#memory-add-btn");


async function loadMemoryPanel() {

    if (!memoryListElement || !memoryPendingElement) return;

    memoryListElement.textContent = "Loading...";

    try {

        const [memoriesResponse, pendingResponse] = await Promise.all([
            fetch(`${BACKEND_URL}/memories`),
            fetch(`${BACKEND_URL}/memory/suggestions`)
        ]);

        const memories = await handleFileApiResponse(memoriesResponse);
        const pending = await handleFileApiResponse(pendingResponse);

        memoryPendingElement.innerHTML = "";

        pending.suggestions.forEach(suggestion => {

            memoryPendingElement.appendChild(
                buildSuggestionCard(suggestion, loadMemoryPanel)
            );

        });

        memoryListElement.innerHTML = "";

        if (!memories.memories.length) {

            memoryListElement.textContent =
                "Nothing saved yet. Aethery will only remember " +
                "what you approve.";

            return;

        }

        memories.memories.forEach(memory => {

            const row = document.createElement("div");
            row.className = "memory-row";

            const text = document.createElement("span");
            text.className = "memory-row-text";
            text.textContent = memory.content;

            const tag = document.createElement("span");
            tag.className = "memory-tag";
            tag.textContent = memory.category;

            const remove = document.createElement("button");
            remove.type = "button";
            remove.className = "memory-btn";
            remove.textContent = "Delete";

            remove.addEventListener("click", async () => {

                if (!confirm("Delete this memory?")) return;

                try {

                    const response = await fetch(
                        `${BACKEND_URL}/memories/${memory.id}`,
                        { method: "DELETE" }
                    );

                    await handleFileApiResponse(response);

                    loadMemoryPanel();

                } catch (error) {

                    alert(`Could not delete the memory: ${error.message}`);

                }

            });

            row.append(text, tag, remove);

            memoryListElement.appendChild(row);

        });

    } catch (error) {

        console.error("Aethery memory panel error:", error);

        memoryListElement.textContent =
            "Unable to load memories. Please check that Flask is running.";

    }

}


async function addMemoryFromPanel() {

    if (!memoryInput) return;

    const content = memoryInput.value.trim();

    if (!content) return;

    try {

        const response = await fetch(
            `${BACKEND_URL}/memories`,
            {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ content, category: "general" })
            }
        );

        await handleFileApiResponse(response);

        memoryInput.value = "";

        loadMemoryPanel();

    } catch (error) {

        alert(`Could not save the memory: ${error.message}`);

    }

}


if (memoryAddButton) {
    memoryAddButton.addEventListener("click", addMemoryFromPanel);
}

if (memoryInput) {
    memoryInput.addEventListener("keydown", event => {

        if (event.key === "Enter") {
            event.preventDefault();
            addMemoryFromPanel();
        }

    });
}

if (menus.memory && menus.memory.button) {
    menus.memory.button.addEventListener("click", () => {
        setTimeout(() => {
            if (currentView === "memory") loadMemoryPanel();
        }, 50);
    });
}


// ======================================================
// MAIN SEND MESSAGE FUNCTION (STREAMING)
// ======================================================

async function sendMessage() {

    if (!messageInput) return;

    const typedMessage = messageInput.value.trim();

    const attachments = pendingAttachments.slice();

    if (!typedMessage && attachments.length === 0) return;

    // Must match the text the backend uses when only files are sent.
    const message =
        typedMessage || "Please analyse the attached file(s).";

    let chat = getCurrentChat();

    if (!chat) {
        chat = createNewChat();
    }

    const chatId = chat.id;

    const requestKey = String(chatId);

    if (pendingChats.has(requestKey)) {
        return;
    }

    pendingChats.add(requestKey);

    const isFirstMessage = chat.messages.length === 0;

    if (isFirstMessage) {

        const titleSource = typedMessage || attachments[0].name;

        chat.title = titleSource.length > 25
            ? titleSource.substring(0, 25) + "..."
            : titleSource;

    }

    const userEntry = saveMessage("user", message, chatId);

    if (userEntry && attachments.length) {

        userEntry.attachments = attachments.map(file => ({
            id: file.id,
            name: file.name
        }));

        saveChats();

    }

    clearPendingAttachments();

    clearInput();

    setView("chat");

    renderMessages(chatId);

    renderRecentChats();

    const typingIndicator = showTypingIndicator();

    let history;

    if (isFirstMessage) {

        history = getPreviousChatHistory(chatId, 20);

    } else {

        history = normalizeHistory(
            getCurrentChatHistory(chat).slice(0, -1)
        );

    }

    if (sendButton) {
        sendButton.disabled = true;
    }

    let fullText = "";
    let webSources = [];
    let liveBubble = null;
    let liveContent = null;
    let renderQueued = false;
    let replySaved = false;
    let unlocked = false;

    const isViewing = () =>
        currentView === "chat" &&
        String(currentChatId) === String(chatId);

    const unlock = () => {

        if (unlocked) return;

        unlocked = true;

        hideTypingIndicator(typingIndicator);

        pendingChats.delete(requestKey);

        if (sendButton) {
            sendButton.disabled = false;
        }

    };

    const paintLiveBubble = () => {

        renderQueued = false;

        if (!isViewing()) return;

        if (!liveBubble || !liveBubble.isConnected) {

            liveBubble = document.createElement("div");
            liveBubble.className = "message assistant streaming";

            liveContent = document.createElement("div");
            liveContent.className = "message-content";

            liveBubble.appendChild(liveContent);

            chatArea.appendChild(liveBubble);

        }

        const nearBottom =
            chatArea.scrollHeight -
            chatArea.scrollTop -
            chatArea.clientHeight < 140;

        const formatted = renderMarkdown(fullText);

        if (formatted !== null) {
            liveContent.innerHTML = formatted;
        } else {
            liveContent.textContent = fullText;
        }

        if (nearBottom) {
            chatArea.scrollTop = chatArea.scrollHeight;
        }

    };

    const handleEvent = event => {

        // "Searching the web..." or "Creating your image..."
        if (event.type === "status") {

            if (typingIndicator && typingIndicator.isConnected && event.text) {
                typingIndicator.textContent = event.text;
            }

            return;

        }

        if (event.type === "sources") {

            webSources = Array.isArray(event.sources) ? event.sources : [];

            return;

        }

        // The picture itself arrives inside the reply text (Markdown).
        if (event.type === "image") return;

        if (event.type === "chunk") {

            fullText += event.text || "";

            hideTypingIndicator(typingIndicator);

            if (!renderQueued) {
                renderQueued = true;
                requestAnimationFrame(paintLiveBubble);
            }

            return;

        }

        if (event.type === "done") {

            if (
                typeof event.response !== "string" ||
                !event.response.trim()
            ) {
                throw new Error("The backend returned an empty response.");
            }

            if (!conversations.some(
                item => String(item.id) === String(chatId)
            )) {
                throw new Error(
                    "The conversation could not be found when the response arrived."
                );
            }

            replySaved = true;

            if (liveBubble && liveBubble.isConnected) {
                liveBubble.remove();
            }

            saveMessage(
                "assistant",
                appendSources(event.response, event.sources || webSources),
                chatId
            );

            renderRecentChats();

            if (isViewing()) {

                setView("chat");

                renderMessages(chatId);

                scrollToBottom();

            }

            if (
                window.aetherySettings &&
                window.aetherySettings.autoRead &&
                isViewing()
            ) {

                const speakButtons =
                    chatArea.querySelectorAll(".speak-btn");

                if (speakButtons.length) {
                    speakButtons[speakButtons.length - 1].click();
                }

            }

            // The reply is complete, so the chat can be used again
            // while memory suggestions are still being prepared.
            unlock();

            return;

        }

        if (event.type === "memory") {

            showMemorySuggestions(event.suggestions);

            return;

        }

        if (event.type === "error") {

            throw new Error(event.error || "Unknown backend error.");

        }

    };

    try {

        const response = await fetch(
            `${BACKEND_URL}/chat/stream`,
            {
                method: "POST",

                headers: {
                    "Content-Type": "application/json"
                },

                body: JSON.stringify({
                    conversation_id: String(chatId),
                    message: message,
                    history: history,
                    file_ids: attachments.map(file => file.id)
                })
            }
        );

        if (!response.ok || !response.body) {

            // Throws a readable error for normal JSON error replies.
            await readBackendResponse(response);

            throw new Error("The backend did not return a reply stream.");

        }

        const reader = response.body.getReader();
        const decoder = new TextDecoder();

        let buffer = "";

        while (true) {

            const { value, done } = await reader.read();

            if (done) break;

            buffer += decoder.decode(value, { stream: true });

            let boundary;

            while ((boundary = buffer.indexOf("\n\n")) !== -1) {

                const rawEvent = buffer.slice(0, boundary);

                buffer = buffer.slice(boundary + 2);

                const line = rawEvent
                    .split("\n")
                    .find(item => item.startsWith("data: "));

                if (!line) continue;

                let event;

                try {
                    event = JSON.parse(line.slice(6));
                } catch (parseError) {
                    continue;
                }

                handleEvent(event);

            }

        }

        if (!replySaved) {

            throw new Error(
                "The connection was interrupted before the reply finished."
            );

        }

    } catch (error) {

        console.error("Aethery request error:", error);

        if (liveBubble && liveBubble.isConnected) {
            liveBubble.remove();
        }

        if (!replySaved) {

            const savedChat = conversations.find(
                item => String(item.id) === String(chatId)
            );

            if (savedChat) {

                const errorMessage =
                    error instanceof TypeError
                        ? "Unable to connect to Aethery's backend. Please check that Flask is running."
                        : "Aethery encountered an error: " + error.message;

                saveMessage(
                    "assistant",
                    errorMessage,
                    chatId,
                    true
                );

                if (isViewing()) {

                    setView("chat");

                    renderMessages(chatId);

                }

            }

        }

    } finally {

        unlock();

        if (isViewing()) {

            const savedChat = getCurrentChat();

            if (savedChat) {

                if (welcomeScreen) {

                    welcomeScreen.style.display =
                        savedChat.messages.length > 0
                            ? "none"
                            : "flex";

                }

                if (chatArea) {

                    chatArea.style.display =
                        savedChat.messages.length > 0
                            ? "flex"
                            : "none";

                }

                if (inputContainer) {
                    inputContainer.style.display = "block";
                }

                scrollToBottom();

            }

        }

    }

}


// ======================================================
// DELETE ALL CHATS
// ======================================================

async function deleteSavedChats() {

    const confirmed = confirm(
        "Are you sure you want to delete ALL saved conversations?"
    );

    if (!confirmed) return;

    const chatIds = conversations.map(chat => chat.id);

    conversations = [];

    currentChatId = null;

    const storageKeys = window.aetheryStorageKeys();

    localStorage.removeItem(storageKeys.chats);

    localStorage.removeItem(storageKeys.current);

    pendingChats.clear();

    renderRecentChats();

    renderMessages();

    setView("chat");

    await Promise.allSettled(

        chatIds.map(chatId =>

            fetch(
                `${BACKEND_URL}/conversations/${encodeURIComponent(chatId)}`,
                {
                    method: "DELETE"
                }
            )

        )

    );

}


// ======================================================
// ATTACHMENT BUTTON
// ======================================================


// ======================================================
// AETHERY FILE UPLOAD AND LIBRARY
// ======================================================

const addButton = document.querySelector("#add-btn");
const attachmentInput = document.querySelector("#attachment-input");
const folderInput = document.querySelector("#folder-input");

const libraryFilesContainer =
    document.querySelector("#library-files");

const uploadFolderButton =
    document.querySelector("#upload-folder-btn");

const refreshLibraryButton =
    document.querySelector("#refresh-library-btn");


// ------------------------------------------------------
// FILE API RESPONSE HANDLER
// ------------------------------------------------------

async function handleFileApiResponse(response) {

    let data;

    try {
        data = await response.json();
    } catch (error) {
        throw new Error("The server returned an invalid response.");
    }

    if (!response.ok) {
        throw new Error(
            data.error || `Server error: ${response.status}`
        );
    }

    return data;
}


// ------------------------------------------------------
// FILE SIZE FORMATTER
// ------------------------------------------------------

function formatLibraryFileSize(bytes) {

    if (!Number.isFinite(Number(bytes))) {
        return "Unknown size";
    }

    if (bytes < 1024) {
        return `${bytes} B`;
    }

    if (bytes < 1048576) {
        return `${(bytes / 1024).toFixed(1)} KB`;
    }

    return `${(bytes / 1048576).toFixed(1)} MB`;
}


// ------------------------------------------------------
// UPLOAD SELECTED FILES OR FOLDER
// ------------------------------------------------------

async function uploadSelectedFiles(fileList) {

    const files = Array.from(fileList || []);

    if (!files.length) return;

    if (files.length > 100) {
        alert("You can upload a maximum of 100 files at once.");
        return;
    }

    const formData = new FormData();

    files.forEach(file => {

        formData.append("files", file);

        formData.append(
            "relative_paths",
            file.webkitRelativePath || file.name
        );

    });

    if (addButton) addButton.disabled = true;

    if (uploadFolderButton) {
        uploadFolderButton.disabled = true;
    }

    try {

        const response = await fetch(
            `${BACKEND_URL}/files/upload`,
            {
                method: "POST",
                body: formData
            }
        );

        const data = await handleFileApiResponse(response);

        alert(
            `${data.files.length} file(s) uploaded successfully!`
        );

        await loadLibraryFiles();

    } catch (error) {

        console.error("Aethery upload error:", error);

        alert(`Upload failed: ${error.message}`);

    } finally {

        if (addButton) addButton.disabled = false;

        if (uploadFolderButton) {
            uploadFolderButton.disabled = false;
        }

        if (attachmentInput) {
            attachmentInput.value = "";
        }

        if (folderInput) {
            folderInput.value = "";
        }

    }

}


// ------------------------------------------------------
// LOAD LIBRARY FILES
// ------------------------------------------------------

async function loadLibraryFiles() {

    if (!libraryFilesContainer) return;

    libraryFilesContainer.textContent = "Loading your files...";

    try {

        const response = await fetch(
            `${BACKEND_URL}/files`
        );

        const data = await handleFileApiResponse(response);

        renderLibraryFiles(data.files || []);

    } catch (error) {

        console.error("Aethery Library error:", error);

        libraryFilesContainer.textContent =
            "Unable to load your Library. Check that Flask is running.";

    }

}


// ------------------------------------------------------
// DISPLAY LIBRARY FILES
// ------------------------------------------------------

function renderLibraryFiles(files) {

    if (!libraryFilesContainer) return;

    // Pictures created by Aethery live in the Images menu instead.
    files = files.filter(file => file.kind !== "generated");

    libraryFilesContainer.replaceChildren();

    if (!files.length) {

        const emptyMessage = document.createElement("p");

        emptyMessage.className = "library-empty";

        emptyMessage.textContent =
            "Your Library is empty. Upload a file or folder to get started.";

        libraryFilesContainer.appendChild(emptyMessage);

        return;
    }

    files.forEach(file => {

        const row = document.createElement("div");

        row.className = "library-file-row";


        // FILE DETAILS

        const details = document.createElement("div");

        details.className = "library-file-details";

        const fileName = document.createElement("strong");

        fileName.className = "library-file-name";

        fileName.textContent =
            file.relative_path || file.name;

        const metadata = document.createElement("span");

        metadata.className = "library-file-meta";

        metadata.textContent =
            `${formatLibraryFileSize(file.size)} · ` +
            new Date(file.uploaded_at).toLocaleDateString();

        details.append(fileName, metadata);


        // FILE ACTIONS

        const actions = document.createElement("div");

        actions.className = "library-file-actions";


        // DOWNLOAD

        const downloadButton = document.createElement("a");

        downloadButton.href =
            `${BACKEND_URL}/files/${encodeURIComponent(file.id)}/download`;

        downloadButton.textContent = "Download";

        downloadButton.className = "library-file-download";

        downloadButton.setAttribute("download", "");


        // DELETE

        const deleteButton = document.createElement("button");

        deleteButton.type = "button";

        deleteButton.textContent = "Delete";

        deleteButton.className = "library-file-delete";

        deleteButton.addEventListener("click", () => {

            deleteLibraryFile(file.id, file.name);

        });


        actions.append(downloadButton, deleteButton);

        row.append(details, actions);

        libraryFilesContainer.appendChild(row);

    });

}


// ------------------------------------------------------
// DELETE LIBRARY FILE
// ------------------------------------------------------

async function deleteLibraryFile(fileId, fileName) {

    const confirmed = confirm(
        `Are you sure you want to delete "${fileName}"?`
    );

    if (!confirmed) return;

    try {

        const response = await fetch(
            `${BACKEND_URL}/files/${encodeURIComponent(fileId)}`,
            {
                method: "DELETE"
            }
        );

        await handleFileApiResponse(response);

        await loadLibraryFiles();

    } catch (error) {

        console.error("Aethery file deletion error:", error);

        alert(`Unable to delete file: ${error.message}`);

    }

}


// ------------------------------------------------------
// ATTACHMENT BUTTON
// ------------------------------------------------------

if (addButton && attachmentInput) {

    addButton.addEventListener("click", () => {

        attachmentInput.click();

    });

    attachmentInput.addEventListener("change", () => {

        attachFilesToChat(attachmentInput.files);

    });

}


// ------------------------------------------------------
// FOLDER UPLOAD BUTTON
// ------------------------------------------------------

if (uploadFolderButton && folderInput) {

    uploadFolderButton.addEventListener("click", () => {

        folderInput.click();

    });

    folderInput.addEventListener("change", () => {

        uploadSelectedFiles(folderInput.files);

    });

}


// ------------------------------------------------------
// LIBRARY REFRESH BUTTON
// ------------------------------------------------------

if (refreshLibraryButton) {

    refreshLibraryButton.addEventListener("click", () => {

        loadLibraryFiles();

    });

}


// ------------------------------------------------------
// AUTOMATIC LIBRARY LOADING
// ------------------------------------------------------

const libraryMenuButton = document.querySelector("#library");

if (libraryMenuButton) {

    libraryMenuButton.addEventListener("click", () => {

        setTimeout(() => {

            loadLibraryFiles();

        }, 100);

    });

}



// ======================================================
// IMAGES GALLERY (pictures created by Aethery)
// ======================================================

const imagesGallery =
    document.querySelector("#images-gallery");

const refreshImagesButton =
    document.querySelector("#refresh-images-btn");


function isGeneratedImage(file) {

    return Boolean(file) && file.kind === "generated";

}


async function loadImagesGallery() {

    if (!imagesGallery) return;

    imagesGallery.textContent = "Loading your images...";

    try {

        const response = await fetch(`${BACKEND_URL}/files`);

        const data = await handleFileApiResponse(response);

        renderImagesGallery(data.files || []);

    } catch (error) {

        console.error("Aethery images error:", error);

        imagesGallery.textContent =
            "Unable to load your images. Check that Flask is running.";

    }

}


function renderImagesGallery(files) {

    if (!imagesGallery) return;

    imagesGallery.replaceChildren();

    const images = files
        .filter(isGeneratedImage)
        .sort(
            (a, b) =>
                new Date(b.uploaded_at) - new Date(a.uploaded_at)
        );

    if (!images.length) {

        const empty = document.createElement("p");

        empty.className = "images-gallery-empty";

        empty.textContent =
            "No images yet. Ask Aethery to create one in the chat, " +
            "or pick a style above.";

        imagesGallery.appendChild(empty);

        return;

    }

    images.forEach(file => {

        const viewUrl =
            `${BACKEND_URL}/files/${encodeURIComponent(file.id)}/view`;

        const description = file.prompt || file.name;

        const card = document.createElement("figure");

        card.className = "gallery-card";


        // PICTURE (opens full size in a new tab)

        const open = document.createElement("a");

        open.href = viewUrl;
        open.target = "_blank";
        open.rel = "noopener noreferrer";
        open.title = "Open full size";

        const picture = document.createElement("img");

        picture.src = viewUrl;
        picture.alt = description;
        picture.loading = "lazy";

        open.appendChild(picture);


        // CAPTION

        const caption = document.createElement("figcaption");

        caption.textContent =
            description.length > 110
                ? description.slice(0, 107) + "..."
                : description;

        const date = document.createElement("span");

        date.className = "gallery-date";

        date.textContent =
            new Date(file.uploaded_at).toLocaleDateString();

        caption.appendChild(date);


        // ACTIONS

        const actions = document.createElement("div");

        actions.className = "gallery-actions";

        const download = document.createElement("a");

        download.href =
            `${BACKEND_URL}/files/${encodeURIComponent(file.id)}/download`;

        download.textContent = "Download";
        download.className = "library-file-download";
        download.setAttribute("download", "");

        const reuse = document.createElement("button");

        reuse.type = "button";
        reuse.textContent = "Reuse prompt";
        reuse.className = "gallery-reuse";
        reuse.title = "Put this description in the message box";

        reuse.addEventListener("click", () => {

            populateInput(`Create an image: ${description}`);

        });

        const remove = document.createElement("button");

        remove.type = "button";
        remove.textContent = "Delete";
        remove.className = "gallery-delete";

        remove.addEventListener("click", () => {

            deleteGalleryImage(file.id);

        });

        actions.append(download, reuse, remove);

        card.append(open, caption, actions);

        imagesGallery.appendChild(card);

    });

}


async function deleteGalleryImage(fileId) {

    const confirmed = confirm(
        "Delete this image? Chats that show it will no longer " +
        "be able to display it."
    );

    if (!confirmed) return;

    try {

        const response = await fetch(
            `${BACKEND_URL}/files/${encodeURIComponent(fileId)}`,
            {
                method: "DELETE"
            }
        );

        await handleFileApiResponse(response);

        await loadImagesGallery();

    } catch (error) {

        console.error("Aethery image deletion error:", error);

        alert(`Unable to delete image: ${error.message}`);

    }

}


if (refreshImagesButton) {

    refreshImagesButton.addEventListener("click", () => {

        loadImagesGallery();

    });

}


// Reload the gallery every time the Images menu is opened.

const imagesMenuButton = document.querySelector("#images");

if (imagesMenuButton) {

    imagesMenuButton.addEventListener("click", () => {

        setTimeout(() => {

            loadImagesGallery();

        }, 100);

    });

}



// ======================================================
// EVENT LISTENERS
// ======================================================

// New chat.

if (newChatButton) {

    newChatButton.addEventListener(
        "click",
        createNewChat
    );

}


// Sidebar menus.

Object.entries(menus).forEach(
    ([name, { button }]) => {

        if (!button) return;

        button.addEventListener("click", () => {
            toggleMenu(name);
        });

    }
);


// Send button.

if (sendButton) {

    sendButton.type = "button";

    sendButton.addEventListener("click", event => {

        event.preventDefault();

        sendMessage();

    });

}


// Textarea resizing and Enter key.

if (messageInput) {

    messageInput.addEventListener(
        "input",
        autoResizeTextarea
    );

    messageInput.addEventListener(
        "keydown",
        event => {

            if (
                event.key === "Enter" &&
                !event.shiftKey &&
                !event.isComposing
            ) {

                event.preventDefault();

                sendMessage();

            }

        }
    );

}


// Keyboard activation for sidebar navigation items.

document.querySelectorAll(
    ".unordered-list li[role='button']"
).forEach(item => {

    item.addEventListener("keydown", event => {

        if (
            event.key === "Enter" ||
            event.key === " "
        ) {

            event.preventDefault();

            item.click();

        }

    });

});


// ======================================================
// VOICE INPUT (MIC BUTTON)
// ======================================================

const micButton = document.querySelector("#mic-btn");

const SpeechRecognitionAPI =
    window.SpeechRecognition || window.webkitSpeechRecognition;

if (micButton) {

    if (!SpeechRecognitionAPI) {

        // This browser cannot do speech recognition, so hide the button.
        micButton.style.display = "none";

    } else {

        const recognition = new SpeechRecognitionAPI();

        recognition.continuous = false;
        recognition.interimResults = true;
        recognition.lang = navigator.language || "en-US";

        let listening = false;
        let textBeforeSpeech = "";

        recognition.onstart = () => {

            listening = true;

            micButton.classList.add("listening");

            textBeforeSpeech = messageInput.value.trim()
                ? messageInput.value.trim() + " "
                : "";

        };

        recognition.onresult = event => {

            let spoken = "";

            for (let i = 0; i < event.results.length; i++) {
                spoken += event.results[i][0].transcript;
            }

            messageInput.value = textBeforeSpeech + spoken;

            autoResizeTextarea();

        };

        recognition.onerror = event => {

            console.error("Speech recognition error:", event.error);

            if (event.error === "not-allowed") {
                alert(
                    "Microphone access was blocked. " +
                    "Allow it in your browser's site settings."
                );
            }

        };

        recognition.onend = () => {

            listening = false;

            micButton.classList.remove("listening");

            focusInput();

        };

        micButton.addEventListener("click", () => {

            if (listening) {
                recognition.stop();
            } else {

                recognition.lang =
                    (window.aetherySettings &&
                        window.aetherySettings.micLang) ||
                    navigator.language ||
                    "en-US";

                recognition.start();
            }

        });

    }

}


// ======================================================
// INITIALIZE APPLICATION
// ======================================================

// Wait until account.js says the user is logged in.
(window.aetheryReady || Promise.resolve()).then(() => {

    loadChats();

    focusInput();

    console.log(
        "Aethery frontend initialized successfully."
    );

});

const sidebarMenu = document.querySelector("#sidebar") ||
                    document.querySelector(".sidebar") ||
                    document.querySelector("aside");

const floatingAetheryBtn = document.getElementById("floating-aethery-btn");

if (aethery && sidebarMenu) {
    aethery.addEventListener("click", () => {
        sidebarMenu.classList.toggle("closed");

        let menu = document.querySelector(".mainmenu");
        menu.style.marginLeft = sidebarMenu.classList.contains("closed") ? "0" : "250px";

        if (floatingAetheryBtn) {
            floatingAetheryBtn.style.display =
                sidebarMenu.classList.contains("closed") ? "flex" : "none";
        }
    });
}

if (floatingAetheryBtn && sidebarMenu) {
    floatingAetheryBtn.addEventListener("click", () => {
        sidebarMenu.classList.remove("closed");
        floatingAetheryBtn.style.display = "none";
        let menu = document.querySelector(".mainmenu");
        menu.style.marginLeft = sidebarMenu.classList.contains("closed") ? "0" : "250px";
    });
}
