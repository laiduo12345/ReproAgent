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
    let url = Url::parse(address).map_err(|_| "请输入有效的工作台地址")?;
    if !matches!(url.scheme(), "http" | "https")
        || url.port() == Some(0)
        || !url.username().is_empty()
        || url.password().is_some()
        || url.query().is_some()
        || url.fragment().is_some()
        || url.path() != "/"
        || local(&url)
        || url.host_str() == Some("reproagent.invalid")
    {
        return Err("请输入 HTTP 或 HTTPS 站点根地址，不含路径、凭据或查询参数".into());
    }
    Ok(url)
}

// The native probe avoids WebView mixed-content restrictions on a LAN origin.
async fn probe(site: &Url) -> Result<(), String> {
    // Release builds do not initialize the provider used by Tauri's dev server.
    if rustls::crypto::CryptoProvider::get_default().is_none() {
        let _ = rustls::crypto::ring::default_provider().install_default();
    }
    let mut health = site.clone();
    health.set_path("/api/health");
    let mut response = reqwest::Client::builder()
        .timeout(std::time::Duration::from_secs(10))
        .redirect(reqwest::redirect::Policy::none())
        .no_proxy()
        .build()
        .map_err(|_| "无法初始化连接")?
        .get(health)
        .header("Origin", "http://tauri.localhost")
        .send()
        .await
        .map_err(|_| "连接失败，请检查网络、主机地址和端口。")?;
    let invalid = "该地址未提供可访问的 ReproAgent 工作台。";
    if !response.status().is_success() {
        return Err(invalid.into());
    }
    let mut data = Vec::new();
    while let Some(part) = response.chunk().await.map_err(|_| invalid)? {
        if data.len() + part.len() > 4096 {
            return Err(invalid.into());
        }
        data.extend_from_slice(&part);
    }
    let body: serde_json::Value = serde_json::from_slice(&data).map_err(|_| invalid)?;
    if body["workbench"] != 1 || body["status"] != "ok" {
        return Err(invalid.into());
    }
    Ok(())
}

#[tauri::command]
async fn connect_instance(webview: Webview, address: String) -> Result<(), String> {
    let current = webview.url().map_err(|e| e.to_string())?;
    if !local(&current) {
        return Err("请返回连接页选择服务器".into());
    }
    let url = instance(&address)?;
    probe(&url).await?;
    if webview.url().map_err(|e| e.to_string())? != current {
        return Err("连接页面已切换".into());
    }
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
                        if let Some(mut home) = connection.home.clone() {
                            home.set_fragment(Some("choose"));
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
    fn probe_lan_workbench_without_dev_server() {
        use std::io::{Read, Write};
        let server = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let url = instance(&format!("http://{}", server.local_addr().unwrap())).unwrap();
        let worker = std::thread::spawn(move || {
            let (mut conn, _) = server.accept().unwrap();
            let mut request = [0; 1024];
            let n = conn.read(&mut request).unwrap();
            assert!(request[..n].starts_with(b"GET /api/health "));
            conn.write_all(
                b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n{\"workbench\":1,\"status\":\"ok\"}",
            )
            .unwrap();
        });
        tauri::async_runtime::block_on(probe(&url)).unwrap();
        worker.join().unwrap();
    }

    #[test]
    fn http_and_https_sites_without_credentials() {
        assert!(instance("http://192.168.1.4:8020/").is_ok());
        assert!(instance("https://192.168.1.4:8443/").is_ok());
        for url in [
            "http://host:0",
            "http://host/login",
            "http://tauri.localhost",
            "http://a:b@host",
            "file:///etc",
            "https://a:b@example.org",
            "https://host/?token=x",
            "https://tauri.localhost",
        ] {
            assert!(instance(url).is_err());
        }
    }
}
