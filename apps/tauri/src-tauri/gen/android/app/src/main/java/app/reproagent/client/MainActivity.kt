package app.reproagent.client

import android.net.Uri
import android.webkit.CookieManager
import android.webkit.URLUtil
import android.webkit.WebView
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import java.net.URL
import java.net.URLDecoder
import java.net.HttpURLConnection
import kotlin.concurrent.thread

class MainActivity : TauriActivity() {
  override val handleBackNavigation: Boolean = true
  private var pending: String? = null
  private lateinit var view: WebView
  private val allowed = Regex("/api/tasks/[^/]+/(artifacts/[^/]+|runs/[^/]+/reproduction-package)")
  private val save = registerForActivityResult(ActivityResultContracts.CreateDocument("*/*")) { target ->
    val address = pending
    pending = null
    if (target != null && address != null && trusted(address)) download(address, target)
  }

  override fun onPause() {
    CookieManager.getInstance().flush()
    super.onPause()
  }

  private fun trusted(address: String): Boolean {
    val file = Uri.parse(address)
    val site = Uri.parse(view.url ?: return false)
    return (file.scheme == "http" || file.scheme == "https") && site.scheme == file.scheme && site.authority == file.authority &&
      file.userInfo == null && file.query == null && allowed.matches(file.encodedPath ?: "")
  }

  override fun onWebViewCreate(webView: WebView) {
    super.onWebViewCreate(webView)
    view = webView
    webView.setDownloadListener { address, _, disposition, mime, _ ->
      if (!trusted(address) || pending != null) return@setDownloadListener
      val utfName = Regex("filename\\*=UTF-8''([^;]+)", RegexOption.IGNORE_CASE)
        .find(disposition.orEmpty())?.groupValues?.get(1)
      val name = utfName?.let { runCatching { URLDecoder.decode(it, "UTF-8") }.getOrNull() }
        ?: URLUtil.guessFileName(address, disposition, mime)
      pending = address
      save.launch(name.replace(Regex("[/\\\\\\p{Cntrl}]"), "_").take(180))
    }
  }

  private fun download(address: String, target: Uri) {
    val cookie = CookieManager.getInstance().getCookie(address)
    thread(name = "workbench-save") {
      val result = runCatching {
        val http = URL(address).openConnection() as HttpURLConnection
        try {
          http.instanceFollowRedirects = false
          http.connectTimeout = 15000
          http.readTimeout = 60000
          http.setRequestProperty("Accept-Encoding", "identity")
          if (!cookie.isNullOrEmpty()) http.setRequestProperty("Cookie", cookie)
          check(http.responseCode == 200)
          check(http.getHeaderField("Content-Disposition")?.startsWith("attachment") == true)
          val written = http.inputStream.use { input ->
            checkNotNull(contentResolver.openOutputStream(target, "w")).use { output ->
              input.copyTo(output)
            }
          }
          check(http.contentLengthLong < 0 || written == http.contentLengthLong)
        } finally {
          http.disconnect()
        }
      }
      if (result.isFailure) runCatching { contentResolver.delete(target, null, null) }
      runOnUiThread {
        Toast.makeText(this, if (result.isSuccess) "文件已保存" else "保存失败，请检查登录状态和网络", Toast.LENGTH_LONG).show()
      }
    }
  }
}
