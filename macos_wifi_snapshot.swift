import CoreWLAN
import Foundation

struct Snapshot: Codable {
    let schemaVersion: Int
    let platform: String
    let interfacePowerOn: Bool
    let available: Bool
    let rssiDbm: Int?
    let noiseDbm: Int?
    let snrDb: Int?
    let channel: Int?
    let transmitRateMbps: Double?
}

let wifiInterface = CWWiFiClient.shared().interface()
let powerOn = wifiInterface?.powerOn() ?? false
let rssi = wifiInterface?.rssiValue() ?? 0
let noise = wifiInterface?.noiseMeasurement() ?? 0
let available = powerOn && rssi < 0 && noise < 0
let snapshot = Snapshot(
    schemaVersion: 1,
    platform: "macOS CoreWLAN",
    interfacePowerOn: powerOn,
    available: available,
    rssiDbm: available ? rssi : nil,
    noiseDbm: available ? noise : nil,
    snrDb: available ? rssi - noise : nil,
    channel: available ? wifiInterface?.wlanChannel()?.channelNumber : nil,
    transmitRateMbps: available ? wifiInterface?.transmitRate() : nil
)

let data = try JSONEncoder().encode(snapshot)
print(String(decoding: data, as: UTF8.self))
