import java.net.URI

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

val releaseSigning = listOf("MING_TEA_ANDROID_KEYSTORE", "MING_TEA_ANDROID_STORE_PASSWORD",
    "MING_TEA_ANDROID_KEY_ALIAS", "MING_TEA_ANDROID_KEY_PASSWORD").associateWith {
    providers.environmentVariable(it).orNull?.takeIf(String::isNotBlank)
}
require(releaseSigning.values.all { it == null } || releaseSigning.values.all { it != null }) {
    "Configure all four Ming Tea Android release signing variables."
}

android {
    namespace = "systems.ming.assistant"
    compileSdk = 35

    defaultConfig {
        applicationId = "systems.ming.assistant"
        minSdk = 26
        targetSdk = 35
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
        versionCode = providers.gradleProperty("mingVersionCode").orNull?.toInt() ?: 1
        versionName = providers.gradleProperty("mingVersionName").orNull ?: "0.1.0"
        // Ed25519 release public key as single-line base64 SPKI (-PmingReleasePublicKey=...). Empty: never claims "verified".
        val releaseKey = (project.findProperty("mingReleasePublicKey") as String?).orEmpty().filter { it.isLetterOrDigit() || it in "+/=" }
        buildConfigField("String", "MING_RELEASE_PUBLIC_KEY", "\"$releaseKey\"")
        val legacyUpdateUrl = (project.findProperty("mingUpdateManifestUrl") as String?)
            ?: System.getenv("MING_TEA_UPDATE_MANIFEST_URL")
        val updateUrlsRaw = (project.findProperty("mingUpdateManifestUrls") as String?)
            ?: System.getenv("MING_TEA_UPDATE_URLS")
            ?: legacyUpdateUrl
            ?: "https://gitee.com/bai-sca/ming-tea-updates/raw/main/latest.json,https://github.com/bzm2008/ming-os/releases/download/ming-tea-preview/latest.json,https://sca-hub.cn/api/ming-tea/update"
        val updateUrls = updateUrlsRaw.split(',').map(String::trim).filter(String::isNotEmpty).distinct()
        require(updateUrls.isNotEmpty() && updateUrls.all { value ->
            val updateUri = URI(value)
            updateUri.scheme == "https" && updateUri.host != null && updateUri.userInfo == null && updateUri.fragment == null
        }) { "Update manifest URLs must be credential-free HTTPS URLs" }
        val escapedUpdateUrls = updateUrls.joinToString(",") { it.replace("\\", "\\\\").replace("\"", "\\\"") }
        buildConfigField("String", "MING_UPDATE_MANIFEST_URLS", "\"$escapedUpdateUrls\"")
        buildConfigField("String", "MING_UPDATE_MANIFEST_URL", "\"${updateUrls.first()}\"")
        // The optional runtime has a separate signed release channel.
        val liteManifest = providers.gradleProperty("mingLiteManifestUrl").orNull.orEmpty()
        require(liteManifest.isEmpty() || URI(liteManifest).let {
            it.scheme == "https" && it.host != null && it.userInfo == null && it.fragment == null
        }) { "Ming OS Lite manifest must use credential-free HTTPS" }
        val liteKey = providers.gradleProperty("mingLitePublicKey").orNull ?: releaseKey
        if (liteManifest.isNotEmpty()) {
            require(liteKey.isNotEmpty()) { "Configured Ming OS Lite channel requires a verification key" }
            val nativeDirectory = providers.gradleProperty("mingLiteJniDirectory").orNull
            require(nativeDirectory != null && listOf("libming_proot.so", "libming_loader.so",
                "libming_talloc.so", "libandroid-shmem.so").all {
                file(nativeDirectory).resolve("arm64-v8a/$it").isFile
            }) { "Configured Ming OS Lite channel requires all four ARM64 native launcher libraries" }
        }
        require(liteKey.matches(Regex("[A-Za-z0-9+/=]*"))) { "Invalid Ming OS Lite public key" }
        val escapedLiteManifest = liteManifest.replace("\\", "\\\\").replace("\"", "\\\"")
        buildConfigField("String", "MING_LITE_MANIFEST_URL", "\"$escapedLiteManifest\"")
        buildConfigField("String", "MING_LITE_PUBLIC_KEY", "\"$liteKey\"")
    }

    buildFeatures { buildConfig = true }

    // Native executables must be installed by Android, outside writable app data.
    providers.gradleProperty("mingLiteJniDirectory").orNull?.let { directory ->
        sourceSets.getByName("main").jniLibs.srcDir(directory)
    }
    packaging {
        jniLibs {
            useLegacyPackaging = true
            keepDebugSymbols += "**/libming_*.so"
            keepDebugSymbols += "**/libandroid-shmem.so"
        }
    }

    if (releaseSigning.values.all { it != null }) {
        val distributionKey = signingConfigs.create("distribution") {
            storeFile = file(releaseSigning.getValue("MING_TEA_ANDROID_KEYSTORE")!!)
            storePassword = releaseSigning.getValue("MING_TEA_ANDROID_STORE_PASSWORD")
            keyAlias = releaseSigning.getValue("MING_TEA_ANDROID_KEY_ALIAS")
            keyPassword = releaseSigning.getValue("MING_TEA_ANDROID_KEY_PASSWORD")
        }
        buildTypes.named("release") { signingConfig = distributionKey }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

kotlin { jvmToolchain(17) }

dependencies {
    implementation("androidx.core:core-ktx:1.15.0")
    implementation("androidx.activity:activity-ktx:1.10.0")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.8.7")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("org.bouncycastle:bcprov-jdk18on:1.87")
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20240303")
    androidTestImplementation("androidx.test:runner:1.6.2")
    androidTestImplementation("androidx.test.ext:junit:1.2.1")
    androidTestImplementation("com.squareup.okhttp3:mockwebserver:4.12.0")
    androidTestImplementation("com.squareup.okhttp3:okhttp-tls:4.12.0")
}
