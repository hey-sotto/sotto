// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import com.doyledit.sotto.tools.control.Risk
import com.doyledit.sotto.transport.DuplexStream
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import com.doyledit.sotto.transport.SidecarDataPlane
import com.doyledit.sotto.transport.closeOnCancel
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import java.util.concurrent.atomic.AtomicBoolean

/**
 * One tool as the Mac's registry catalog describes it (docs/specs/tools.md section 4.5).
 *
 * Arguments:
 *     name: The stable snake_case registry id, the key a toggle is stored and synced under.
 *     displayName: The human label for a toggle row.
 *     description: The one-line blurb shown under the label.
 *     risk: The risk tier (section 5).
 *     executor: `phone` for a device round trip, `mac` for an in-process tool.
 *     capability: The capability key the phone reports as granted, or null for a Mac-side tool.
 *     unavailableReason: Why the Mac cannot run this tool right now (`no_search_backend` for
 *         `web_search` with no SearXNG configured), or null when it can. Any non-null value
 *         means unavailable, so a reason this build does not know still reads as unavailable.
 */
data class CatalogTool(
    val name: String,
    val displayName: String,
    val description: String,
    val risk: Risk,
    val executor: String,
    val capability: String?,
    val unavailableReason: String? = null,
) {
    /** True when the Mac reports it cannot run this tool at the moment. */
    val unavailable: Boolean get() = unavailableReason != null

    /** True when the phone runs this tool, so its permission state is the phone's to show. */
    val runsOnPhone: Boolean get() = executor == EXECUTOR_PHONE

    companion object {
        /** The `executor` value of a tool the phone runs. */
        const val EXECUTOR_PHONE: String = "phone"
    }
}

/**
 * The app's view of the Mac's tool catalog (`GET /v1/tools`). The Tools screen depends only on
 * this port, so tests supply a fake and an unpaired phone supplies [UnpairedToolCatalogClient].
 */
fun interface ToolCatalogClient {
    /**
     * Fetch every tool the Mac's registry can run, in registry order.
     *
     * @return The live catalog.
     * @throws IllegalStateException when the Mac cannot be reached or refuses the read.
     * @throws kotlinx.serialization.SerializationException when the body is not a catalog.
     */
    suspend fun catalog(): List<CatalogTool>
}

/** The [ToolCatalogClient] used when no Mac is paired: there is no catalog to read. */
object UnpairedToolCatalogClient : ToolCatalogClient {
    override suspend fun catalog(): List<CatalogTool> = error("Pair your Mac to see its tools.")
}

/**
 * A [ToolCatalogClient] that resolves the paired Mac on every call, so a pairing completed
 * after the Tools screen's ViewModel was built still takes effect (the same reason
 * [com.doyledit.sotto.models.PairedModelsClient] exists).
 *
 * Arguments:
 *     resolve: The transport client for the currently paired Mac, or null when none is paired.
 *     ioDispatcher: The dispatcher the trust-store read runs on.
 */
class PairedToolCatalogClient(
    private val resolve: () -> ToolCatalogClient?,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
) : ToolCatalogClient {
    override suspend fun catalog(): List<CatalogTool> =
        withContext(ioDispatcher) {
            val client = resolve() ?: UnpairedToolCatalogClient
            client.catalog()
        }
}

/**
 * The production [ToolCatalogClient]: one `GET /v1/tools` over the iroh passthrough, using the
 * shared [SidecarDataPlane] handshake like the models and tool-policy clients.
 *
 * The whole exchange is bounded by [timeoutMillis] (15 s, matching the link probe), so a Mac
 * that accepts the tunnel and then stalls cannot leave the Tools screen spinning or park a
 * per-session catalog refresh. On expiry the connection is closed, because the reads are
 * blocking socket reads that cancellation cannot interrupt, and the call fails with the same
 * [IllegalStateException] an unreachable Mac raises.
 *
 * Arguments:
 *     connector: Opens one duplex connection to the local sidecar per call.
 *     macPeer: The paired Mac to dial.
 *     ioDispatcher: The dispatcher the blocking socket work runs on.
 *     timeoutMillis: How long the read may take before it is abandoned.
 */
class TunnelingToolCatalogClient(
    private val connector: SidecarConnector,
    macPeer: MacPeer,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val timeoutMillis: Long = DEFAULT_TIMEOUT_MILLIS,
) : ToolCatalogClient {
    private val dataPlane = SidecarDataPlane(macPeer)

    @Suppress("TooGenericExceptionCaught") // a read failed by our own close is the timeout
    override suspend fun catalog(): List<CatalogTool> =
        coroutineScope {
            val connection = withContext(ioDispatcher) { connector.open() }
            val expired = AtomicBoolean(false)
            val deadline =
                launch {
                    delay(timeoutMillis)
                    expired.set(true)
                    runCatching { connection.close() }
                }
            try {
                withContext(ioDispatcher) { connection.closeOnCancel { read(connection) } }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (failure: Exception) {
                if (!expired.get()) throw failure
                throw IllegalStateException("the Mac did not answer the catalog read within $timeoutMillis ms", failure)
            } finally {
                deadline.cancel()
                runCatching { connection.close() }
            }
        }

    private fun read(connection: DuplexStream): List<CatalogTool> {
        val reader = connection.input.bufferedReader()
        val output = connection.output
        dataPlane.handshake(reader, output)

        output.write(SidecarDataPlane.get("/v1/tools").toByteArray())
        output.flush()

        dataPlane.requireSuccess(reader, "the tool catalog read")
        return ToolCatalogCodec.decode(reader.readText().trim())
    }

    companion object {
        /** The read deadline, matching the link probe's: 15 s. */
        const val DEFAULT_TIMEOUT_MILLIS: Long = 15_000L
    }
}

/**
 * The catalog's JSON shape, shared by the wire and the cache so a cached copy is exactly what
 * the Mac sent. A risk this build does not know decodes as [Risk.HIGH], never as a lower tier:
 * a newer Mac must not have its stricter tool shown as safer than it is.
 */
internal object ToolCatalogCodec {
    private val json = Json { ignoreUnknownKeys = true }

    @Serializable
    private data class Wire(val tools: List<WireTool>)

    @Serializable
    private data class WireTool(
        val name: String,
        @SerialName("display_name") val displayName: String,
        val description: String = "",
        val risk: String,
        val executor: String,
        val capability: String? = null,
        @SerialName("unavailable_reason") val unavailableReason: String? = null,
    )

    fun decode(body: String): List<CatalogTool> = json.decodeFromString(Wire.serializer(), body).tools.map(::toTool)

    fun encode(tools: List<CatalogTool>): String = json.encodeToString(Wire.serializer(), Wire(tools.map(::toWire)))

    private fun toWire(tool: CatalogTool): WireTool =
        WireTool(
            tool.name,
            tool.displayName,
            tool.description,
            tool.risk.name.lowercase(),
            tool.executor,
            tool.capability,
            tool.unavailableReason,
        )

    private fun toTool(wire: WireTool): CatalogTool =
        CatalogTool(
            wire.name,
            wire.displayName,
            wire.description,
            riskOf(wire.risk),
            wire.executor,
            wire.capability,
            wire.unavailableReason,
        )

    private fun riskOf(value: String): Risk =
        when (value) {
            "low" -> Risk.LOW
            "medium" -> Risk.MEDIUM
            else -> Risk.HIGH
        }
}
