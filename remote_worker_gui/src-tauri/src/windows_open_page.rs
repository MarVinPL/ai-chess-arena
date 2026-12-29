//! Opens the fallback update page (#949) or a Worker release in the default Windows browser.
//! `ShellExecuteW` gets only an https address built by the app; no process or command line is built here.
use windows_sys::Win32::UI::Shell::ShellExecuteW;
use windows_sys::Win32::UI::WindowsAndMessaging::SW_SHOWNORMAL;

pub(crate) fn open_update_page() -> Result<(), String> {
    open_in_browser(crate::UPDATE_PAGE)
}

pub(crate) fn open_in_browser(address: &str) -> Result<(), String> {
    let wide = |text: &str| text.encode_utf16().chain([0]).collect::<Vec<u16>>();
    let (verb, address) = (wide("open"), wide(address));
    // SAFETY: both strings are NUL-terminated and outlive the call; null is allowed for the rest.
    let result = unsafe {
        ShellExecuteW(std::ptr::null_mut(), verb.as_ptr(), address.as_ptr(),
            std::ptr::null(), std::ptr::null(), SW_SHOWNORMAL)
    };
    // Documented: values above 32 mean success.
    if result as isize > 32 { Ok(()) } else { Err("Nie udało się otworzyć przeglądarki".into()) }
}
