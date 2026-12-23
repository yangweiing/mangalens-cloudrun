package com.mangalens.floating

import android.content.Context

object Prefs {
    private const val FILE = "mangalens_prefs"
    private const val KEY_URL = "server_url"
    private const val KEY_TOKEN = "access_token"
    private const val KEY_LANG = "lang"

    fun getServerUrl(ctx: Context): String =
        ctx.getSharedPreferences(FILE, Context.MODE_PRIVATE).getString(KEY_URL, "") ?: ""

    fun getAccessToken(ctx: Context): String =
        ctx.getSharedPreferences(FILE, Context.MODE_PRIVATE).getString(KEY_TOKEN, "") ?: ""

    fun getLang(ctx: Context): String =
        ctx.getSharedPreferences(FILE, Context.MODE_PRIVATE).getString(KEY_LANG, "ja") ?: "ja"

    fun save(ctx: Context, url: String, token: String, lang: String) {
        ctx.getSharedPreferences(FILE, Context.MODE_PRIVATE).edit()
            .putString(KEY_URL, url.trim())
            .putString(KEY_TOKEN, token.trim())
            .putString(KEY_LANG, lang.trim().ifEmpty { "ja" })
            .apply()
    }
}
