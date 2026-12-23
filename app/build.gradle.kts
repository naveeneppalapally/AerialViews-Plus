import com.android.build.api.variant.HostTestBuilder
import java.io.FileInputStream
import java.util.Properties

plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.google.services) apply false
    alias(libs.plugins.kotlin.parcelize)
    alias(libs.plugins.kotlin.serialization)
    alias(libs.plugins.ksp)
    alias(libs.plugins.android.junit5)
    alias(libs.plugins.firebase.crashlytics) apply false
    alias(libs.plugins.firebase.perf)
    alias(libs.plugins.spotless)
    alias(libs.plugins.baselineprofile)
}

// Only the candidate build supplies the commit and the variant-specific Firebase config.
val diagnosticsCommit = providers.gradleProperty("officialDiagnosticsCommit").orNull
if (diagnosticsCommit != null) {
    require(diagnosticsCommit.matches(Regex("[0-9a-f]{40}")) && file("src/githubRelease/google-services.json").isFile) {
        "Official diagnostics require a full Git SHA and githubRelease Firebase configuration"
    }
    pluginManager.apply("com.google.gms.google-services")
    pluginManager.apply("com.google.firebase.crashlytics")
}

android {
    namespace = "com.neilturner.aerialviews"
    compileSdk = 37

    var betaVersion = ""
    val keyProps = loadProperties("secrets.properties")
    val openWeatherDebug =
        sequenceOf(
            keyProps.getProperty("openWeatherDebug"),
            System.getenv("OPEN_WEATHER_DEBUG"),
            keyProps.getProperty("openWeather"),
            System.getenv("OPEN_WEATHER"),
        ).firstOrNull { !it.isNullOrBlank() } ?: ""
    val openWeatherRelease =
        sequenceOf(
            keyProps.getProperty("openWeather"),
            System.getenv("OPEN_WEATHER"),
            keyProps.getProperty("openWeatherDebug"),
            System.getenv("OPEN_WEATHER_DEBUG"),
        ).firstOrNull { !it.isNullOrBlank() } ?: ""
    val versionProps = loadProperties("version.properties")
    val lastPublishedCode =
        versionProps.getProperty("lastPublishedVersionCode")?.toIntOrNull()
            ?: throw GradleException("version.properties missing valid lastPublishedVersionCode")
    val minVersionCode = lastPublishedCode + 1
    val defaultVersionName =
        versionProps.getProperty("lastPublishedVersionName")?.trim()?.takeIf { it.isNotBlank() }
            ?: throw GradleException("version.properties missing valid lastPublishedVersionName")
    val cliVersionCode = (project.findProperty("versionCode") as String?)?.toIntOrNull()
    if (cliVersionCode != null && cliVersionCode < minVersionCode) {
        throw GradleException("versionCode ($cliVersionCode) must be >= $minVersionCode (above lastPublishedVersionCode)")
    }
    val cliVersionName = (project.findProperty("versionName") as String?)?.trim()?.removePrefix("v")?.takeIf { it.isNotBlank() }
    gradle.taskGraph.whenReady {
        val buildingGithubReleaseArtifact =
            allTasks.any { task ->
                task.path == ":app:packageGithubRelease" || task.path == ":app:bundleGithubRelease"
            }
        if (buildingGithubReleaseArtifact) {
            val strictReleaseRegex = Regex("""^\d+\.\d+\.\d+$""")
            if (cliVersionName == null || !strictReleaseRegex.matches(cliVersionName)) {
                throw GradleException("githubRelease artifact builds require explicit strict -PversionName=X.Y.Z")
            }
            if (cliVersionCode == null) {
                throw GradleException("githubRelease artifact builds require explicit -PversionCode >= $minVersionCode")
            }
        }
    }
    defaultConfig {
        applicationId = "com.naveen.aerialviewsplus"
        minSdk = 24 // Android v7
        targetSdk = 35
        versionCode = cliVersionCode ?: minVersionCode
        versionName = cliVersionName ?: "$defaultVersionName-local"
        betaVersion = "-beta1"

        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"

        val signer = versionProps.getProperty("expectedSignerSha256")
        require(signer.matches(Regex("[0-9a-f]{64}"))) { "Invalid official signing certificate fingerprint" }
        buildConfigField("String", "OFFICIAL_SIGNER", "\"$signer\"")
        buildConfigField("String", "DIAGNOSTICS_COMMIT", "\"${diagnosticsCommit.orEmpty()}\"")
        manifestPlaceholders["analyticsCollectionEnabled"] = false
        manifestPlaceholders["crashlyticsCollectionEnabled"] = false
        manifestPlaceholders["performanceCollectionEnabled"] = false

        // The runtime test config receiver is disabled unless the build opts in with -PtestConfig=true.
        // This keeps it out of distributed builds while still allowing a local release build to be
        // driven from adb, for example when verifying R8 shrunk builds against a real server.
        val testConfigEnabled = (project.findProperty("testConfig") as String?)?.toBooleanStrictOrNull() ?: false
        manifestPlaceholders["testConfigReceiverEnabled"] = testConfigEnabled
        // Lets on-device benchmarks collect their timing marks from release builds, which are the
        // only builds worth measuring. Distributed builds never set -PtestConfig=true.
        buildConfigField("boolean", "TEST_CONFIG", testConfigEnabled.toString())

        buildConfigField("String", "OPEN_WEATHER", "\"$openWeatherDebug\"")
        buildConfigField("String", "BUILD_TIME", "\"${System.currentTimeMillis()}\"")
        buildConfigField("boolean", "ENABLE_YOUTUBE_LOGS", "false")
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_21
        targetCompatibility = JavaVersion.VERSION_21
    }

    buildFeatures {
        viewBinding = true
        buildConfig = true
    }

    lint {
        abortOnError = false
    }

    bundle {
        // Trying this fix for reported crashes
        // https://stackoverflow.com/questions/50471888/android-app-bundle-introduces-resource-not-found-crash-in-android-app
        density {
            @Suppress("UnstableApiUsage")
            enableSplit = false
        }
        // App bundle (not APK) should contain all languages so 'locale switch'
        // feature works on Play Store and Amazon Appstore builds
        // https://stackoverflow.com/a/54862243/247257
        language {
            @Suppress("UnstableApiUsage")
            enableSplit = false
        }
    }

    if (providers.gradleProperty("projectivyGrantFixtures").orNull == "true") {
        // Do not replace a real launcher package on the emulator or change any release variant.
        sourceSets.maybeCreate("githubDebug").apply {
            res.directories.add("src/projectivyGrantFixture/res")
            manifest.srcFile("src/projectivyGrantFixture/AndroidManifest.xml")
        }
        sourceSets.maybeCreate("androidTestGithub").kotlin.directories.add("src/projectivyGrantFixture/androidTest")
    }

    buildTypes {
        debug {
            applicationIdSuffix = ".debug"
            isDebuggable = true
            isMinifyEnabled = false
            // isPseudoLocalesEnabled = true

            // The performance plugin instruments every OkHttp call in the app, which turns the
            // unit tests into a minefield of unmocked Android calls. Debug builds do not need
            // the automatic network metrics, and skipping them also speeds up the build.
            extensions.configure<com.google.firebase.perf.plugin.FirebasePerfExtension> {
                setInstrumentationEnabled(false)
            }
        }
        create("nonMinifiedRelease") {
            initWith(getByName("release"))
            isDebuggable = false
            isMinifyEnabled = false
            isShrinkResources = false
            buildConfigField("boolean", "ENABLE_YOUTUBE_LOGS", "false")
            matchingFallbacks += listOf("release")
        }
        release {
            optimization {
                enable = true
            }
            // isDebuggable = true

            buildConfigField("String", "OPEN_WEATHER", "\"$openWeatherRelease\"")

            extensions.configure<com.google.firebase.perf.plugin.FirebasePerfExtension> {
                setInstrumentationEnabled(diagnosticsCommit != null)
            }
        }
    }

    androidResources {
        localeFilters += listOf("en", "de", "es", "fr", "it", "iw", "he", "ja", "ro", "ru", "tr", "uk", "vi", "zh-rCN")
    }

    packaging {
        resources {
            resources {
                excludes.add("META-INF/INDEX.LIST")
                excludes.add("META-INF/LICENSE")
                excludes.add("META-INF/NOTICE")
                excludes.add("META-INF/*.kotlin_module")
                excludes.add("DebugProbesKt.bin")
                excludes.add("META-INF/androidx.*.version")
                excludes.add("META-INF/native-image/**")
                // JANSI: Windows/Mac/Linux native libs bundled by slf4j-simple — useless on Android
                excludes.add("org/fusesource/jansi/internal/native/**")
                // BouncyCastle PQC binary data — not used on Android
                excludes.add("org/bouncycastle/pqc/crypto/picnic/**")
                excludes.add("org/bouncycastle/pqc/crypto/lms/**")
                // Redundant license/notice files from dependencies
                excludes.add("META-INF/DEPENDENCIES")
                excludes.add("META-INF/LICENSE.txt")
                excludes.add("META-INF/NOTICE.txt")
                excludes.add("META-INF/AL2.0")
                excludes.add("META-INF/LGPL2.1")
                excludes.add("META-INF/ASL2.0")
                excludes.add("META-INF/*.SF")
                excludes.add("META-INF/*.RSA")
                excludes.add("META-INF/*.DSA")
            }
        }
    }

    signingConfigs {
        create("release") {
            storeFile = file(
                System.getenv("KEYSTORE_PATH")
                    ?: "${System.getProperty("user.home")}/.android/aerialviews-plus-release.jks",
            )
            storePassword = System.getenv("KEYSTORE_PASSWORD") ?: ""
            keyAlias = System.getenv("KEY_ALIAS") ?: "aerialviewsplus"
            keyPassword = System.getenv("KEY_PASSWORD") ?: ""
        }
        create("legacy") {
            val releaseProps = loadProperties("signing/legacy.properties")
            storeFile = releaseProps["storeFile"]?.let { file(it) }
            storePassword = releaseProps["storePassword"] as String?
            keyAlias = releaseProps["keyAlias"] as String?
            keyPassword = releaseProps["keyPassword"] as String?
        }
    }

    flavorDimensions += "version"
    productFlavors {
        create("github") {
            signingConfig = signingConfigs.getByName("release")
            dimension = "version"
        }
        create("beta") {
            signingConfig = signingConfigs.getByName("legacy")
            dimension = "version"
            isDefault = true
            versionNameSuffix = betaVersion
        }
        create("googleplay") {
            signingConfig = signingConfigs.getByName("release")
            dimension = "version"
        }
        create("googleplaybeta") {
            signingConfig = signingConfigs.getByName("release")
            dimension = "version"
            versionNameSuffix = betaVersion
        }
        create("amazon") {
            signingConfig = signingConfigs.getByName("release")
            dimension = "version"
        }
        create("fdroid") {
            signingConfig = signingConfigs.getByName("release")
            dimension = "version"

            // The F-Droid flavor leaves the Firebase libraries out (see firebaseFlavors below), so
            // the performance plugin must not rewrite network calls to classes that aren't there.
            extensions.configure<com.google.firebase.perf.plugin.FirebasePerfExtension> {
                setInstrumentationEnabled(false)
            }
        }
    }

    // Using this method https://stackoverflow.com/a/30548238/247257
    sourceSets {
        getByName("github").kotlin.directories.add("src/common/java")
        getByName("beta").kotlin.directories.add("src/common/java")
        getByName("googleplay").kotlin.directories.add("src/common/java")
        getByName("googleplaybeta").kotlin.directories.add("src/common/java")
        getByName("amazon").kotlin.directories.add("src/common/java")
        getByName("fdroid").kotlin.directories.add("src/fdroid/java")
    }

    compileOptions {
        isCoreLibraryDesugaringEnabled = true
    }
}

androidComponents {
    // AGP enables unit tests for debug by default. The fork also runs the GitHub release suite in CI.
    beforeVariants(selector().withName("githubRelease")) { variant ->
        variant.hostTests.getValue(HostTestBuilder.UNIT_TEST_TYPE).enable = true
    }
}

ksp {
    arg("room.schemaLocation", "$projectDir/schemas")
}

spotless {
    kotlin {
        target("src/**/*.kt")
        ktlint()
        trimTrailingWhitespace()
        endWithNewline()
    }
    format("misc") {
        target("**/*.md", "**/.gitignore")
        trimTrailingWhitespace()
        endWithNewline()
    }
}

dependencies {
    // Support all favors except F-Droid
    val firebaseFlavors = listOf(
        "github", "beta", "googleplay", "googleplaybeta", "amazon"
    )
    firebaseFlavors.forEach { flavor ->
        "${flavor}Implementation"(platform(libs.firebase.bom))
        "${flavor}Implementation"(libs.bundles.firebase)
    }

    implementation(libs.bundles.kotlin)
    implementation(libs.bundles.androidx)
    implementation(libs.bundles.flowbus)
    implementation(libs.bundles.kotpref)
    implementation(libs.bundles.coil)
    implementation(libs.bundles.retrofit)

    implementation(libs.bundles.ktor)
    implementation(libs.room3.runtime)
    ksp(libs.room3.compiler)
    implementation(libs.sqlite.framework)
    implementation(libs.bundles.exoplayer)
    implementation(libs.media3.dash)
    implementation(libs.media3.container)
    implementation(libs.smbj)
    implementation(libs.timber)
    implementation(libs.slf4j.simple)
    implementation(libs.work.runtime.ktx)
    implementation(project(":youtube-core"))
    implementation(libs.newpipe.extractor) {
        exclude(group = "com.google.protobuf", module = "protobuf-javalite")
    }

    debugImplementation(libs.leakcanary)

    testImplementation(libs.junit.jupiter.api)
    testImplementation(libs.mockk)
    testImplementation(libs.mockwebserver)
    testImplementation(libs.coroutines.test)
    testImplementation(libs.sqlite.bundled.jvm)
    testImplementation(libs.ktor.server.test.host)
    testImplementation(libs.ktor.client.content.negotiation)
    testRuntimeOnly(libs.junit.jupiter.engine)
    if (providers.gradleProperty("projectivyGrantFixtures").orNull == "true") {
        val client = rootProject.project(":projectivy-grant-client")
        for (role in listOf("allowed", "other")) {
            val apk = client.layout.buildDirectory.file("outputs/apk/$role/debug/projectivy-grant-client-$role-debug.apk")
            add("androidTestUtil", files(apk).builtBy("${client.path}:assemble${role.replaceFirstChar { it.uppercaseChar() }}Debug"))
        }
    }
    androidTestImplementation(libs.runner)
    androidTestImplementation(libs.junit)
    androidTestImplementation(libs.espresso.core)

    implementation(libs.profileinstaller)
    "baselineProfile"(project(":baselineprofile"))
    implementation(project(":projectivyapi"))

    coreLibraryDesugaring(libs.desugar.jdk.libs)
}

tasks.withType<Test>().configureEach {
    useJUnitPlatform()
    maxParallelForks = (Runtime.getRuntime().availableProcessors() / 2).coerceAtLeast(1)
    jvmArgs("-XX:+EnableDynamicAgentLoading", "-Xmx1024m")
    testLogging {
        exceptionFormat = org.gradle.api.tasks.testing.logging.TestExceptionFormat.FULL
        events("started", "skipped", "passed", "failed")
        showStandardStreams = true
    }
}

fun loadProperties(fileName: String): Properties {
    return Properties().apply {
        val propertiesFile = rootProject.file(fileName)
        if (propertiesFile.exists()) {
            load(FileInputStream(propertiesFile))
        }
    }
}
