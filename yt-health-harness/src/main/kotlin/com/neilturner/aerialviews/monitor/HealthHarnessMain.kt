package com.neilturner.aerialviews.monitor

import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import java.io.File
import kotlin.system.exitProcess

private val prettyJson =
    Json {
        prettyPrint = true
        encodeDefaults = true
    }

private val lenientJson =
    Json {
        ignoreUnknownKeys = true
    }

fun main(args: Array<String>) {
    var batchFile: String? = null
    var videoId: String? = null
    var quality = "1080p"
    var hdrSupported = false
    var probeBytes = 65_536
    var retryAttempts = 2
    var delayMs = 1_500L
    var outputPath: String? = null
    var offlineSimulate = false
    var playbackProfile = "screensaver"

    var index = 0
    while (index < args.size) {
        when (args[index]) {
            "--batch-file" -> {
                batchFile = args.getOrNull(++index)
            }

            "--video-id" -> {
                videoId = args.getOrNull(++index)
            }

            "--quality" -> {
                quality = args.getOrNull(++index) ?: quality
            }

            "--hdr" -> {
                hdrSupported = true
            }

            "--probe-bytes" -> {
                probeBytes = args.getOrNull(++index)?.toIntOrNull() ?: probeBytes
            }

            "--retry-attempts" -> {
                retryAttempts = args.getOrNull(++index)?.toIntOrNull() ?: retryAttempts
            }

            "--delay-ms" -> {
                delayMs = args.getOrNull(++index)?.toLongOrNull() ?: delayMs
            }

            "--output" -> {
                outputPath = args.getOrNull(++index)
            }

            "--offline-simulate" -> {
                offlineSimulate = true
            }

            "--profile" -> {
                playbackProfile = args.getOrNull(++index) ?: playbackProfile
            }

            "--help", "-h" -> {
                println(
                    """
                    Usage: yt-health-harness [--batch-file <json> | --video-id <id>] [--quality <2160p|1080p|best>] [--profile <screensaver|projectivy>] [--hdr] [--probe-bytes <n>] [--retry-attempts <n>] [--delay-ms <n>] [--offline-simulate] [--output <file>]
                    """.trimIndent(),
                )
                return
            }
        }
        index++
    }

    val input =
        when {
            !batchFile.isNullOrBlank() -> {
                val raw = File(batchFile).readText(Charsets.UTF_8)
                lenientJson.decodeFromString<HarnessBatchInput>(raw)
            }

            !videoId.isNullOrBlank() -> {
                HarnessBatchInput(
                    requests =
                        listOf(
                            HarnessVideoRequest(
                                videoId = videoId,
                                quality = quality,
                                hdrSupported = hdrSupported,
                                playbackProfile = playbackProfile,
                                probeBytes = probeBytes,
                            ),
                        ),
                    retryAttempts = retryAttempts,
                    delayBetweenRequestsMs = delayMs,
                )
            }

            else -> {
                System.err.println("Missing --batch-file or --video-id")
                exitProcess(2)
            }
        }

    val runner =
        if (offlineSimulate) {
            HealthHarnessRunner.offlineSimulatedRunner()
        } else {
            HealthHarnessRunner()
        }
    val output = runner.runBatch(input)
    val serialized = prettyJson.encodeToString(output)
    if (!outputPath.isNullOrBlank()) {
        File(outputPath).apply {
            parentFile?.mkdirs()
            writeText(serialized + "\n", Charsets.UTF_8)
        }
    } else {
        println(serialized)
    }
}
