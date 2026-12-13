plugins {
    alias(libs.plugins.kotlin.jvm)
    alias(libs.plugins.kotlin.serialization)
    alias(libs.plugins.spotless)
    application
}

kotlin {
    jvmToolchain(21)
}

application {
    mainClass = "com.neilturner.aerialviews.monitor.HealthHarnessMainKt"
}

spotless {
    kotlin {
        target("src/**/*.kt")
        ktlint()
        trimTrailingWhitespace()
        endWithNewline()
    }
}

dependencies {
    implementation(project(":youtube-core"))
    // Restore NewPipe runtime dependencies excluded by the Android-facing core.
    runtimeOnly(libs.newpipe.extractor)
    implementation(libs.kotlin.stdlib)
    implementation(libs.okhttp)
    implementation(libs.kotlinx.serialization.json)

    testImplementation(libs.junit.jupiter.api)
    testImplementation(libs.mockwebserver)
    testRuntimeOnly(libs.junit.jupiter.engine)
    testRuntimeOnly(libs.junit.platform.launcher)
}

val generateHarnessMeta by tasks.registering {
    val outputDir = layout.buildDirectory.dir("generated/resources/meta")
    val newpipeVersion = libs.versions.newpipe
    inputs.property("newpipeVersion", newpipeVersion)
    outputs.dir(outputDir)
    doLast {
        val dir = outputDir.get().asFile
        dir.mkdirs()
        File(dir, "yt-health-harness-meta.properties").writeText("newpipe.version=${newpipeVersion.get()}\n")
    }
}

sourceSets.main {
    resources.srcDir(generateHarnessMeta)
}

tasks.withType<Test>().configureEach {
    useJUnitPlatform()
    testLogging {
        exceptionFormat = org.gradle.api.tasks.testing.logging.TestExceptionFormat.FULL
        events("started", "skipped", "passed", "failed")
    }
}
