pluginManagement {
    repositories {
        google {
            content {
                includeGroupByRegex("com\\.android.*")
                includeGroupByRegex("com\\.google.*")
                includeGroupByRegex("androidx.*")
            }
        }
        mavenCentral()
        gradlePluginPortal()
    }
}

plugins {
	id("org.gradle.toolchains.foojay-resolver-convention") version "1.0.0"
}

@Suppress("UnstableApiUsage")
dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        mavenCentral()
        gradlePluginPortal()
        maven { url = uri("https://jitpack.io") }
    }
}

rootProject.name = "Aerial Views"
include(":app")
include(":projectivyapi")
include(":baselineprofile")
include(":microbenchmark")
include(":youtube-core")
include(":yt-health-harness")

// Standalone helper APKs exist only for the opt-in emulator test; never app dependencies.
if (providers.gradleProperty("projectivyGrantFixtures").orNull == "true") {
    include(":projectivy-grant-client")
    project(":projectivy-grant-client").projectDir = file("app/src/projectivyGrantFixture/client")
}
