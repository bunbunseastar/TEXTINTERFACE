package ati.app

import android.app.Activity
import android.content.Intent
import android.os.Build
import android.os.Bundle
import android.widget.LinearLayout

/**
 * 「关于」页：这是什么、版本、使用说明和已知问题、数据放在哪、怎么完全退出、花钱的事、要了哪些权限。
 * 只是给人看的说明，不改任何设置。
 */
class AboutActivity : Activity() {

    private val app: AtiApp get() = application as AtiApp
    private val log by lazy { app.logs.logger("ati.ui") }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val (page, content) = settingsPage(getString(R.string.about_title))
        column = content
        setContentView(page)

        content.addView(textLine(getString(R.string.about_intro), 14f, R.color.ati_text))
        content.addView(spacer(14))
        content.addView(textLine(getString(R.string.version_line, BuildConfig.VERSION_NAME, BuildConfig.VERSION_CODE), 14f, R.color.ati_text))
        content.addView(
            textLine(getString(if (BuildConfig.DEBUG) R.string.about_build_debug else R.string.about_build_release), 12f, R.color.ati_dim)
        )
        content.addView(textLine(getString(R.string.system_line, Build.VERSION.RELEASE, Build.MANUFACTURER, Build.MODEL), 12f, R.color.ati_dim))

        section(R.string.about_section_docs)
        content.addView(
            buttonRow(
                textButton(getString(R.string.about_guide)) { openDoc(DocActivity.GUIDE) },
                textButton(getString(R.string.about_known)) { openDoc(DocActivity.KNOWN_ISSUES) },
            )
        )

        section(R.string.about_section_data)
        content.addView(textLine(getString(R.string.about_data), 14f, R.color.ati_dim))

        section(R.string.about_section_exit)
        content.addView(textLine(getString(R.string.about_exit), 14f, R.color.ati_dim))

        section(R.string.about_section_cost)
        content.addView(textLine(getString(R.string.about_cost), 14f, R.color.ati_dim))

        section(R.string.about_section_permissions)
        content.addView(textLine(getString(R.string.about_permissions), 14f, R.color.ati_dim))

        section(R.string.about_section_battery)
        content.addView(textLine(getString(R.string.about_battery), 14f, R.color.ati_dim))
        content.addView(spacer(10))
        content.addView(
            buttonRow(textButton(getString(R.string.about_battery_open)) { startActivity(Intent(this, AutonomyActivity::class.java)) })
        )
        log.info("打开了关于页")
    }

    private lateinit var column: LinearLayout

    private fun section(title: Int) {
        column.addView(spacer(22))
        column.addView(textLine(getString(title), 16f, R.color.ati_text))
        column.addView(spacer(6))
    }

    private fun openDoc(name: String) {
        startActivity(Intent(this, DocActivity::class.java).putExtra(DocActivity.EXTRA_NAME, name))
    }
}
