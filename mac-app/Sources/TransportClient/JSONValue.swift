// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// A minimal JSON value used to build control requests and to parse the free-form
/// `result` and event `data` objects before decoding them into typed models.
///
/// The control protocol's typed shapes are decoded with `Codable`; this enum is only
/// the untyped intermediary, so nothing here needs to know the field names in advance.
enum JSONValue: Equatable {
    case null
    case bool(Bool)
    case int(Int)
    case double(Double)
    case string(String)
    case array([JSONValue])
    case object([String: JSONValue])

    /// The child value for a key, or nil when this is not an object with that key.
    subscript(key: String) -> JSONValue? {
        guard case let .object(fields) = self else {
            return nil
        }
        return fields[key]
    }

    /// The string payload, or nil when this is not a string.
    var stringValue: String? {
        guard case let .string(value) = self else {
            return nil
        }
        return value
    }
}

extension JSONValue: Codable {
    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if container.decodeNil() {
            self = .null
        } else if let value = try? container.decode(Bool.self) {
            self = .bool(value)
        } else if let value = try? container.decode(Int.self) {
            self = .int(value)
        } else if let value = try? container.decode(Double.self) {
            self = .double(value)
        } else if let value = try? container.decode(String.self) {
            self = .string(value)
        } else if let value = try? container.decode([JSONValue].self) {
            self = .array(value)
        } else if let value = try? container.decode([String: JSONValue].self) {
            self = .object(value)
        } else {
            throw DecodingError.dataCorruptedError(
                in: container,
                debugDescription: "unsupported JSON value"
            )
        }
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        switch self {
        case .null:
            try container.encodeNil()
        case let .bool(value):
            try container.encode(value)
        case let .int(value):
            try container.encode(value)
        case let .double(value):
            try container.encode(value)
        case let .string(value):
            try container.encode(value)
        case let .array(value):
            try container.encode(value)
        case let .object(value):
            try container.encode(value)
        }
    }
}

/// Encodes a JSON value into one compact control line (no trailing newline).
func encodeLine(_ value: JSONValue) throws -> String {
    let data = try JSONEncoder().encode(value)
    return String(bytes: data, encoding: .utf8) ?? ""
}

/// Parses one control line into a response or an event (transport.md section 2.3).
///
/// An object carrying an `event` key is an event; otherwise it is a response correlated
/// by its `id`. A malformed or non-object line throws `SidecarError.malformedMessage`.
func parseControlMessage(_ line: String) throws -> ControlMessage {
    guard let data = line.data(using: .utf8),
          let value = try? JSONDecoder().decode(JSONValue.self, from: data),
          case .object = value
    else {
        throw SidecarError.malformedMessage
    }

    if let name = value["event"]?.stringValue {
        return .event(ControlEvent(name: name, data: value["data"]))
    }

    guard let id = value["id"]?.stringValue else {
        throw SidecarError.malformedMessage
    }
    var controlError: ControlError?
    if let error = value["error"], let code = error["code"]?.stringValue {
        controlError = ControlError(code: code, message: error["message"]?.stringValue ?? "")
    }
    return .response(ControlResponse(id: id, result: value["result"], error: controlError))
}

/// Decodes a parsed JSON value into a typed model by re-encoding it, so the models keep
/// their `Codable` field mapping without a second hand-written parser.
func decode<Value: Decodable>(_: Value.Type, from value: JSONValue?) throws -> Value {
    let data = try JSONEncoder().encode(value ?? .object([:]))
    return try JSONDecoder().decode(Value.self, from: data)
}
