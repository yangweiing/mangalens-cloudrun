package com.mangalens.floating

import java.io.BufferedReader
import java.io.DataOutputStream
import java.io.InputStreamReader
import java.net.HttpURLConnection
import java.net.SocketTimeoutException
import java.net.URL
import java.net.UnknownHostException

object TranslatorClient {

    data class Result(val ok: Boolean, val text: String, val elapsedSec: String? = null)

    fun buildEndpoint(rawUrl: String, lang: String): String {
        var base = rawUrl.trim()
        if (base.isEmpty()) return ""
        val qIdx = base.indexOf('?')
        if (qIdx >= 0) {
            base = base.substring(0, qIdx)
        }
        base = base.trimEnd('/')
        val translateUrl = if (base.endsWith("/translate")) base else "$base/translate"
        return "$translateUrl?format=text&lang=${lang.ifEmpty { "ja" }}"
    }

    fun translate(rawUrl: String, token: String, lang: String, jpegBytes: ByteArray): Result {
        val endpoint = buildEndpoint(rawUrl, lang)
        if (endpoint.isEmpty()) {
            return Result(false, "请先打开 MangaLens 填好云端地址")
        }

        val boundary = "----MangaLensBoundary${System.currentTimeMillis()}"
        var conn: HttpURLConnection? = null
        return try {
            conn = (URL(endpoint).openConnection() as HttpURLConnection).apply {
                requestMethod = "POST"
                doOutput = true
                doInput = true
                useCaches = false
                connectTimeout = 15_000
                readTimeout = 45_000
                setRequestProperty("Content-Type", "multipart/form-data; boundary=$boundary")
                if (token.isNotBlank()) {
                    setRequestProperty("X-Access-Token", token.trim())
                }
            }

            DataOutputStream(conn.outputStream).use { out ->
                out.writeBytes("--$boundary\r\n")
                out.writeBytes("Content-Disposition: form-data; name=\"image\"; filename=\"screen.jpg\"\r\n")
                out.writeBytes("Content-Type: image/jpeg\r\n\r\n")
                out.write(jpegBytes)
                out.writeBytes("\r\n--$boundary--\r\n")
                out.flush()
            }

            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            val body = if (stream != null) {
                BufferedReader(InputStreamReader(stream, Charsets.UTF_8)).use { it.readText() }
            } else {
                ""
            }
            val elapsed = conn.getHeaderField("x-mangalens-elapsed")

            when {
                code in 200..299 -> {
                    val trimmed = body.trim()
                    Result(true, trimmed.ifEmpty { "未识别到漫画对白" }, elapsed)
                }
                code == 401 || code == 403 -> Result(false, "访问密码不对（HTTP $code），请检查 Access Token")
                else -> Result(false, "翻译失败（HTTP $code）\n${body.take(180)}")
            }
        } catch (_: SocketTimeoutException) {
            Result(false, "请求超时，请检查梯子/网络是否通畅")
        } catch (_: UnknownHostException) {
            Result(false, "无法连接服务器，请检查云端地址或梯子")
        } catch (e: Exception) {
            Result(false, "网络异常：${e.localizedMessage ?: e.javaClass.simpleName}")
        } finally {
            conn?.disconnect()
        }
    }
}
