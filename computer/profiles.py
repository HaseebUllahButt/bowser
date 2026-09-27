"""Give agents a browser profile on the sidecar display, driven by Playwright MCP.

A profile can be open in only one browser process, and the user keeps
browsing while the agent works. Bowser therefore copies the parts of the
chosen profile that hold logins, once, into its own data directory. Later runs
reuse that copy, so the agent's own logins persist; --refresh copies again.
"""

import json
import os
import shutil

PLAYWRIGHT_MCP = "@playwright/mcp@0.0.82"
CONFIG_HOME = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
DATA = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "bowser-computer")
# name: (user data directory under XDG_CONFIG_HOME, executable, flags file read by its launcher)
BROWSERS = {
    "chromium": ("chromium", "chromium", "chromium-flags.conf"),
    "chrome": ("google-chrome", "google-chrome-stable", "chrome-flags.conf"),
    "brave": ("BraveSoftware/Brave-Browser", "brave", "brave-flags.conf"),
}
# What logins, saved passwords, autofill, and site storage need; caches, history,
# and extensions stay behind. Cookies live in Network/ in current versions.
KEEP = ("Network", "Cookies", "Cookies-journal", "Login Data", "Login Data-journal",
        "Login Data For Account", "Login Data For Account-journal", "Web Data", "Web Data-journal",
        "Account Web Data", "Account Web Data-journal", "Preferences", "Secure Preferences",
        "Local Storage", "IndexedDB")
# Per-site IndexedDB above this is offline app data (mail, chat), not a login.
SITE_DATA_LIMIT = 5 * 1024 * 1024


class ProfileError(Exception):
    pass


def local_state(browser):
    path = os.path.join(CONFIG_HOME, BROWSERS[browser][0], "Local State")
    try:
        with open(path, encoding="utf-8") as file:
            return json.load(file).get("profile", {})
    except (OSError, ValueError):
        return None


def available(which):
    """List every profile of every installed browser."""
    found = []
    for browser, (_, executable, _) in BROWSERS.items():
        state = local_state(browser)
        if state is None or not which(executable):
            continue
        for directory, info in sorted(state.get("info_cache", {}).items()):
            found.append({"browser": browser, "profile": directory, "name": info.get("name"),
                          "last_used": directory == state.get("last_used")})
    return found


def resolve(which, browser, wanted):
    """Find a profile by its directory ("Profile 3") or display name ("work")."""
    choices = [item for item in available(which) if browser in (None, item["browser"])]
    if not choices:
        raise ProfileError("No installed Chromium-family browser profiles were found")
    if wanted is None:
        matches = [item for item in choices if item["last_used"]] or choices
        return matches[0]
    matches = [item for item in choices if wanted.lower() in (item["profile"].lower(), (item["name"] or "").lower())]
    if len(matches) != 1:
        listing = "; ".join(f"{item['browser']}: {item['name']} ({item['profile']})" for item in choices)
        problem = "is ambiguous; add --browser" if matches else "was not found"
        raise ProfileError(f"Profile {wanted!r} {problem}. Available: {listing}")
    return matches[0]


def copy_in_use(user_data_dir):
    try:
        owner = os.readlink(os.path.join(user_data_dir, "SingletonLock"))
    except OSError:
        return False
    pid = owner.rpartition("-")[2]
    return pid.isdigit() and os.path.exists(f"/proc/{pid}")


def tree_size(path):
    return sum(os.path.getsize(os.path.join(root, name)) for root, _, names in os.walk(path) for name in names)


def copy_files(source, target):
    """Copy a file or tree, skipping files the live browser removes mid-copy."""
    if os.path.isfile(source):
        paths = [(source, target)]
    else:
        paths = [(os.path.join(root, name), os.path.join(target, os.path.relpath(os.path.join(root, name), source)))
                 for root, _, names in os.walk(source) for name in names]
    for origin, destination in paths:
        os.makedirs(os.path.dirname(destination), mode=0o700, exist_ok=True)
        try:
            shutil.copy2(origin, destination)
        except FileNotFoundError:
            pass


def copy_profile(profile, refresh=False):
    """Return the agent's user data directory, copying the profile's logins the first time."""
    browser, directory = profile["browser"], profile["profile"]
    source = os.path.join(CONFIG_HOME, BROWSERS[browser][0])
    target = os.path.join(DATA, "profiles", browser, directory)
    copy = os.path.join(target, directory)
    if os.path.isdir(copy) and not refresh:
        return target
    if copy_in_use(target):
        raise ProfileError(f"The agent's copy of {profile['name']!r} is open in another browser session")
    # Build the copy beside the old one and swap it in, so an interrupted copy is never used.
    partial = copy + ".partial"
    shutil.rmtree(partial, ignore_errors=True)
    os.makedirs(partial, mode=0o700)
    for private in (os.path.dirname(os.path.dirname(target)), os.path.dirname(target), target):
        os.chmod(private, 0o700)  # The copy holds live sessions.
    for name in KEEP:
        origin = os.path.join(source, directory, name)
        if name != "IndexedDB":
            if os.path.exists(origin):
                copy_files(origin, os.path.join(partial, name))
            continue
        for site in os.listdir(origin) if os.path.isdir(origin) else ():
            if tree_size(os.path.join(origin, site)) <= SITE_DATA_LIMIT:
                copy_files(os.path.join(origin, site), os.path.join(partial, name, site))
    copy_files(os.path.join(source, "Local State"), os.path.join(target, "Local State"))
    shutil.rmtree(copy, ignore_errors=True)
    os.replace(partial, copy)
    return target


def password_store(browser):
    """Use the same keyring backend as the user's own launches so saved logins decrypt."""
    try:
        with open(os.path.join(CONFIG_HOME, BROWSERS[browser][2]), encoding="utf-8") as file:
            for line in file:
                if line.strip().startswith("--password-store="):
                    return line.strip()
    except OSError:
        pass
    return None


def playwright_config(executable, user_data_dir, profile_directory, store, output_dir, idle_minutes):
    args = ["--ozone-platform=wayland", "--disable-sync", "--disk-cache-size=67108864"]  # 64 MB cache
    if profile_directory:
        args.append(f"--profile-directory={profile_directory}")
    if store:
        args.append(store)
    browser = {
        "browserName": "chromium",
        "launchOptions": {
            "executablePath": executable,
            "headless": False,
            "args": args,
            # Playwright forces a mock keyring, which would lock the agent out of the copied logins.
            "ignoreDefaultArgs": ["--password-store=basic", "--use-mock-keychain"],
        },
        "contextOptions": {"viewport": None},  # Follow the real window instead of emulating a size.
    }
    if user_data_dir:
        browser["userDataDir"] = user_data_dir
    else:
        browser["isolated"] = True
    return {
        "browser": browser,
        "outputDir": output_dir,
        "outputMaxSize": 200 * 1024 * 1024,  # Snapshots and screenshots pile up during long QA runs.
        "allowUnrestrictedFileAccess": True,
        "filePaths": "absolute",
        # Playwright sleeps "settle" ms after every action, 500 by default; navigations
        # triggered in that window still get a full wait for the page to load.
        "timeouts": {"idle": int(idle_minutes * 60_000), "settle": 150},
        "console": {"level": "error"},  # Only errors reach the agent's context.
    }
