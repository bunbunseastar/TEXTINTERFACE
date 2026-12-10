package ati.app

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import ati.core.log.Logger
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * 存模型服务的密钥。
 *
 * 密钥不是原样存的：先用安卓系统密钥库里的一把钥匙加密（AES-GCM），存下来的只是密文，
 * 放在应用自己的私有目录里。那把钥匙由系统保管，拿不出这台手机，别的应用也用不了。
 * 所以把密文拷到别处也解不开；系统的备份、换机搬家本来就不带这个应用的数据。
 *
 * 密钥不进日志。这里的日志只说「哪一家的密钥存了、清了、解不开」，不带密钥本身。
 *
 * 每家服务各存各的（[service] 是 core 里那张预设表的名字）。都在主线程里用。
 */
class KeyVault(context: Context, private val log: Logger) {

    private val store = context.getSharedPreferences("ati_keys", Context.MODE_PRIVATE)

    /** 这一家存着密钥（不保证解得开）。 */
    fun has(service: String): Boolean = store.contains(ENTRY + service)

    /** 取出这一家的密钥。没存过、或者解不开（例如系统的钥匙没了）时是 null。 */
    fun get(service: String): String? {
        val packed = store.getString(ENTRY + service, null) ?: return null
        return try {
            val bytes = Base64.decode(packed, Base64.NO_WRAP)
            require(bytes.size > IV_BYTES) { "太短" }
            val key = secretKey(create = false) ?: error("系统密钥库里的钥匙不在了")
            val cipher = Cipher.getInstance(TRANSFORMATION)
            cipher.init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(TAG_BITS, bytes, 0, IV_BYTES))
            cipher.updateAAD(service.toByteArray(Charsets.UTF_8))
            String(cipher.doFinal(bytes, IV_BYTES, bytes.size - IV_BYTES), Charsets.UTF_8)
        } catch (error: Exception) {
            log.warning("存着的 $service 密钥解不开（${error.javaClass.simpleName}），当作没有填")
            null
        }
    }

    /** 存下这一家的密钥（盖掉原来的）。存不上时返回 false。 */
    fun put(service: String, apiKey: String): Boolean {
        return try {
            val key = secretKey(create = true) ?: error("系统密钥库不给钥匙")
            val cipher = Cipher.getInstance(TRANSFORMATION)
            cipher.init(Cipher.ENCRYPT_MODE, key)
            cipher.updateAAD(service.toByteArray(Charsets.UTF_8))
            val sealed = cipher.doFinal(apiKey.toByteArray(Charsets.UTF_8))
            val iv = cipher.iv
            check(iv.size == IV_BYTES) { "系统给的随机数长度不对" }
            store.edit().putString(ENTRY + service, Base64.encodeToString(iv + sealed, Base64.NO_WRAP)).apply()
            log.info("存下了 $service 的密钥（${apiKey.length} 个字符，已加密）")
            true
        } catch (error: Exception) {
            log.error("$service 的密钥没存上（${error.javaClass.simpleName}）")
            false
        }
    }

    fun clear(service: String) {
        if (!has(service)) return
        store.edit().remove(ENTRY + service).apply()
        log.info("清掉了 $service 的密钥")
    }

    private fun secretKey(create: Boolean): SecretKey? {
        val keystore = KeyStore.getInstance(KEYSTORE).apply { load(null) }
        (keystore.getKey(ALIAS, null) as? SecretKey)?.let { return it }
        if (!create) return null
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE)
        generator.init(
            KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build()
        )
        return generator.generateKey()
    }

    private companion object {
        const val KEYSTORE = "AndroidKeyStore"
        const val ALIAS = "ati.apikeys.v1"
        const val TRANSFORMATION = "AES/GCM/NoPadding"
        const val IV_BYTES = 12
        const val TAG_BITS = 128
        const val ENTRY = "key."
    }
}
