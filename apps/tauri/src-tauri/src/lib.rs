use std::sync::Mutex;
use tauri::{Manager, Url, Webview};
use tauri_plugin_opener::OpenerExt;

#[derive(Default)]
struct Connection {
    home: Option<Url>,
    origin: Option<String>,
}

fn local(url: &Url) -> bool {
    matches!(
        (url.scheme(), url.host_str()),
        ("tauri", Some("localhost")) | ("http" | "https", Some("tauri.localhost"))
    ) && url.port().is_none()
}

fn instance(address: &str) -> Result<Url, String> {
    let url = Url::parse(address).map_err(|_| "请输入有效的 HTTPS 地址")?;
    if url.scheme() != "https"
        || !url.username().is_empty()
        || url.password().is_some()
        || url.query().is_some()
        || url.fragment().is_some()
        || url.path() != "/"
        || local(&url)
        || url.host_str() == Some("reproagent.invalid")
    {
        return Err("请输入 HTTPS 站点根地址，不含路径、凭据或查询参数".into());
    }
    Ok(url)
}

#[tauri::command]
async fn connect_instance(webview: Webview, address: String) -> Result<(), String> {
    let current = webview.url().map_err(|e| e.to_string())?;
    if !local(&current) {
        return Err("请返回连接页选择服务器".into());
    }
    let url = instance(&address)?;
    {
        let state = webview.state::<Mutex<Connection>>();
        let mut connection = state.lock().unwrap();
        connection.home = Some(current);
        connection.origin = Some(url.origin().ascii_serialization());
    }
    webview.navigate(url).map_err(|e| e.to_string())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .manage(Mutex::new(Connection::default()))
        .plugin(tauri_plugin_opener::init())
        .plugin(
            tauri::plugin::Builder::<tauri::Wry>::new("navigation")
                .on_navigation(|webview, url| {
                    if local(url) {
                        return true;
                    }
                    let state = webview.state::<Mutex<Connection>>();
                    let mut connection = state.lock().unwrap();
                    if url.as_str() == "https://reproagent.invalid/disconnect" {
                        connection.origin = None;
                        if let Some(home) = connection.home.clone() {
                            let view = webview.clone();
                            tauri::async_runtime::spawn(async move {
                                let _ = view.navigate(home);
                            });
                        }
                        return false;
                    }
                    if connection.origin.as_deref() == Some(&url.origin().ascii_serialization()) {
                        return true;
                    }
                    if matches!(url.scheme(), "https" | "http")
                        && url.username().is_empty()
                        && url.password().is_none()
                    {
                        let _ = webview
                            .app_handle()
                            .opener()
                            .open_url(url.as_str(), None::<&str>);
                    }
                    false
                })
                .build(),
        )
        .invoke_handler(tauri::generate_handler![connect_instance])
        .run(tauri::generate_context!())
        .expect("ReproAgent client failed to start");
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_https_sites_without_credentials() {
        assert!(instance("https://192.168.1.4:8443/").is_ok());
        for url in [
            "http://host",
            "file:///etc",
            "https://a:b@example.org",
            "https://host/?token=x",
            "https://tauri.localhost",
        ] {
            assert!(instance(url).is_err());
        }
    }
}
