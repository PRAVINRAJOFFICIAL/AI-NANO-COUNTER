import { initializeApp } from "https://www.gstatic.com/firebasejs/10.12.2/firebase-app.js";
import {
    getAuth,
    GoogleAuthProvider,
    signInWithPopup,
    signOut
} from "https://www.gstatic.com/firebasejs/10.12.2/firebase-auth.js";

const firebaseConfig = {
    apiKey: "AIzaSyCm8FFxomYy0E_K6ZhW38iZWIbnvr0xPqo",
    authDomain: "ai-nano-counter-87b7c.firebaseapp.com",
    databaseURL: "https://ai-nano-counter-87b7c-default-rtdb.firebaseio.com",
    projectId: "ai-nano-counter-87b7c",
    storageBucket: "ai-nano-counter-87b7c.firebasestorage.app",
    messagingSenderId: "552178964022",
    appId: "1:552178964022:web:220b8c24e619fd7eebaa97",
    measurementId: "G-D14DY41KWL"
};

const app = initializeApp(firebaseConfig);
const auth = getAuth(app);
const provider = new GoogleAuthProvider();
provider.setCustomParameters({ prompt: "select_account" });

let firebaseIdToken = null;
let supabaseClient = null;

async function initializeSupabaseIdentityBridge() {
    if (!firebaseIdToken) return null;
    const configResponse = await fetch("/api/supabase-config", {
        headers: { "Accept": "application/json" }
    });
    if (!configResponse.ok) return null;
    const config = await configResponse.json();
    if (!config.url || !config.anonKey) return null;
    const supabaseModule = await import(
        "https://esm.sh/@supabase/supabase-js@2"
    );
    supabaseClient = supabaseModule.createClient(
        config.url,
        config.anonKey,
        {
            accessToken: async () => firebaseIdToken
        }
    );
    return supabaseClient;
}

console.log("=== FIREBASE AUTH DEBUG ===");
console.log("Firebase projectId:", app.options.projectId);
console.log("Firebase authDomain:", app.options.authDomain);
console.log("Current hostname:", window.location.hostname);
console.log("Current origin:", window.location.origin);

const googleButton = document.getElementById("google-login-btn");
const loginStatus = document.getElementById("google-login-status");
const originalButtonLabel = googleButton
    ? googleButton.querySelector(".google-btn-label")?.textContent || "Continue with Google"
    : "Continue with Google";

function showLoginStatus(message, isError = false) {
    if (!loginStatus) return;
    loginStatus.textContent = message;
    loginStatus.className = `login-status${isError ? " login-status-error" : ""}`;
}

function setButtonLoading(isLoading) {
    if (!googleButton) return;

    googleButton.disabled = isLoading;
    googleButton.querySelector(".google-btn-label").textContent = isLoading
        ? "Signing in..."
        : originalButtonLabel;
}

async function googleLogin() {
    if (!googleButton || googleButton.disabled) return;

    setButtonLoading(true);
    showLoginStatus("");

    try {
        const result = await signInWithPopup(auth, provider);
        const idToken = await result.user.getIdToken();
        firebaseIdToken = idToken;

        const response = await fetch("/verify_token", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ idToken })
        });

        const data = await response.json();

        if (data.success && data.redirect) {
            if (data.refreshToken) {
                firebaseIdToken = await result.user.getIdToken(true);
                await fetch("/verify_token", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ idToken: firebaseIdToken })
                });
            }
            try {
                await initializeSupabaseIdentityBridge();
            } catch (_bridgeError) {
                console.warn("Supabase identity bridge is not configured.");
            }
            window.location.href = data.redirect;
            return;
        }

        throw new Error(data.message || "Authentication failed. Please try again.");
    } catch (error) {
        console.error("Google sign-in failed:", error);

        const messages = {
            "auth/popup-blocked": "Google Sign-In was blocked. Please allow pop-ups and try again.",
            "auth/popup-closed-by-user": "Google Sign-In was cancelled.",
            "auth/cancelled-popup-request": "Google Sign-In was cancelled before it could finish.",
            "auth/account-exists-with-different-credential": "This Google account is already linked to another sign-in method. Please use that method to continue.",
            "auth/unauthorized-domain": "This domain is not authorized for Google Sign-In. Authorize the current Firebase domain in Firebase Authentication settings.",
            "auth/network-request-failed": "A network error occurred. Check your connection and try again."
        };

        showLoginStatus(
            messages[error.code] || "Authentication failed. Please try again.",
            true
        );
    } finally {
        setButtonLoading(false);
    }
}

const logoutButtons = document.querySelectorAll("[data-logout-button]");
logoutButtons.forEach((button) => {
    button.addEventListener("click", async () => {
        button.disabled = true;

        try {
            firebaseIdToken = null;
            supabaseClient = null;
            await signOut(auth);
        } catch (error) {
            console.error("Firebase logout failed:", error);
        }

        const logoutForm = document.createElement("form");
        logoutForm.method = "post";
        logoutForm.action = "/logout";
        document.body.append(logoutForm);
        logoutForm.submit();
    });
});

if (googleButton) {
    googleButton.addEventListener("click", googleLogin);
}

export { auth, googleLogin };