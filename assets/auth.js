/* Accounts, through Supabase Auth. Loaded by the account pages, after
   site.js (which holds the project URL and public anon key), and by
   watchlist.js on other pages only when someone is signed in. The pinned
   supabase-js build is fetched only once both keys are set.

   Access is not gated yet: everyone sees all content. planOf() is the one
   place a later subscription check reads the user's plan from. */
(() => {
    "use strict";

    const SUPABASE_JS = {
        src: "https://cdn.jsdelivr.net/npm/@supabase/supabase-js@2.120.1/dist/umd/supabase.js",
        integrity: "sha384-FwcSWLQVADltHPNUvAcFYVAWQOxfo21+ooyn1d4/w2k41CctUzs4Fn9o3nO11RE7"
    };

    const { supabaseUrl, supabaseAnonKey } = window.APEX_CONFIG || {};
    const configured = Boolean(supabaseUrl && supabaseAnonKey);
    const pageUrl = path => (window.Site ? window.Site.page(path) : new URL(path, location.href).href);

    const loadLibrary = () => new Promise((resolve, reject) => {
        if (window.supabase) { resolve(window.supabase); return; }
        const script = document.createElement("script");
        script.src = SUPABASE_JS.src;
        script.integrity = SUPABASE_JS.integrity;
        script.crossOrigin = "anonymous";
        script.onload = () => (window.supabase ? resolve(window.supabase) : reject(new Error("supabase-js did not load")));
        script.onerror = () => reject(new Error("The sign-in service could not be reached."));
        document.head.append(script);
    });

    /** Resolves to the Supabase client, or null while accounts are not switched on. */
    const ready = configured
        ? loadLibrary().then(lib => lib.createClient(supabaseUrl, supabaseAnonKey, {
            auth: { persistSession: true, autoRefreshToken: true, detectSessionInUrl: true }
        }))
        : Promise.resolve(null);

    const NOT_READY = { data: null, error: { message: "Accounts are not switched on yet." } };
    const call = fn => ready.then(client => (client ? fn(client) : NOT_READY), error => ({ data: null, error }));

    const PLANS = Object.freeze({
        free: { name: "Free", note: "Every page is open to everyone while subscriptions are being set up." }
    });

    window.Auth = Object.freeze({
        configured,
        ready,
        PLANS,

        /** The user's plan. Set app_metadata.plan from the server side, never from the browser. */
        planOf: user => {
            const plan = user && user.app_metadata && user.app_metadata.plan;
            return plan && PLANS[plan] ? plan : "free";
        },

        /** Whether the signed-in user has app_metadata.role "admin", which only the server
            side can set. Asks Supabase, as the copy in this browser may be old or edited.
            It decides what a page shows; it does not protect data the browser can fetch. */
        isAdmin: () => call(client => client.auth.getUser()).then(({ data }) =>
            Boolean(data && data.user && data.user.app_metadata && data.user.app_metadata.role === "admin"), () => false),

        /** Everything is open for now; later this compares planOf(user) with the content's tier. */
        canView: () => true,

        session: () => call(client => client.auth.getSession()).then(result => (result.data ? result.data.session : null)),

        onChange: callback => ready.then(client => (client ? client.auth.onAuthStateChange(callback) : null)),

        signUp: (email, password) => call(client => client.auth.signUp({
            email, password, options: { emailRedirectTo: pageUrl("account/") }
        })),

        signIn: (email, password) => call(client => client.auth.signInWithPassword({ email, password })),

        signOut: () => call(client => client.auth.signOut()),

        sendReset: email => call(client => client.auth.resetPasswordForEmail(email, { redirectTo: pageUrl("account/reset") })),

        updatePassword: password => call(client => client.auth.updateUser({ password })),

        /** Deletes the signed-in user's account and everything saved with it
            (public.delete_my_account), then forgets the session in this browser. */
        deleteAccount: () => call(async client => {
            const result = await client.rpc("delete_my_account");
            if (!result.error) await client.auth.signOut({ scope: "local" });
            return result;
        })
    });
})();
