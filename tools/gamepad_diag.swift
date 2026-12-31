import Foundation
import GameController
import IOKit.hid

setbuf(stdout, nil)

GCController.shouldMonitorBackgroundEvents = true
GCController.startWirelessControllerDiscovery {}

let deadline = Date(timeIntervalSinceNow: 3.0)
while GCController.controllers().isEmpty && Date() < deadline {
    RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.05))
}

guard let ctrl = GCController.controllers().first, let gp = ctrl.extendedGamepad else {
    print("ERROR: No GCController extendedGamepad found!")
    exit(1)
}

// Raw IOKit listener for rid=2 (AC Home) and raw rid=1 button13 / stick checks
var rawRid2Count = 0
var rawBtn13Seen = false
var rawLastRep1 = [UInt8]()
var rawRep1Count = 0

let mgr = IOHIDManagerCreate(kCFAllocatorDefault, IOOptionBits(kIOHIDOptionsTypeNone))
let matches: [[String: Any]] = [
    [kIOHIDVendorIDKey: 0x045E, kIOHIDProductIDKey: 0x02E0],
    [kIOHIDVendorIDKey: 0x045E, kIOHIDProductIDKey: 0x02FD],
]
IOHIDManagerSetDeviceMatchingMultiple(mgr, matches as CFArray)
IOHIDManagerOpen(mgr, IOOptionBits(kIOHIDOptionsTypeNone))
var hidBuf = [UInt8](repeating: 0, count: 64)
if let devs = IOHIDManagerCopyDevices(mgr) as? Set<IOHIDDevice>, let dev = devs.first {
    let cb: IOHIDReportCallback = { _, _, _, _, reportID, report, len in
        if reportID == 2 {
            rawRid2Count += 1
            let v = len >= 2 ? report[1] : 0
            print("  [RAW HID] Report 0x02 (Guide/Home) val=\(v)")
        } else if reportID == 1 && len >= 16 {
            rawRep1Count += 1
            rawLastRep1 = Array(UnsafeBufferPointer(start: report, count: Int(len)))
            if len >= 17 && (report[15] & 0x10) != 0 && !rawBtn13Seen {
                rawBtn13Seen = true
                print("  [RAW HID] Report 0x01 Button 13 (Xbox/Home bit 0x10) pressed!")
            }
        }
    }
    IOHIDDeviceRegisterInputReportCallback(dev, &hidBuf, hidBuf.count, cb, nil)
    IOHIDDeviceScheduleWithRunLoop(dev, CFRunLoopGetCurrent(), CFRunLoopMode.defaultMode.rawValue)
}

print("=== CONTROLLER READY ===")
print("Vendor:   \(ctrl.vendorName ?? "nil") | Category: \(ctrl.productCategory)")
if let bat = ctrl.battery {
    print("Battery:  \(Int(bat.batteryLevel * 100))% (state=\(bat.batteryState.rawValue))")
}

// Wait up to 60s for user to press A to start 20s test
var started = false
gp.buttonA.pressedChangedHandler = { _, _, pressed in
    if pressed { started = true }
}
let waitEnd = Date(timeIntervalSinceNow: 60.0)
print("Waiting for A press to start 20s test...")
while !started && Date() < waitEnd {
    RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.02))
}
if !started {
    print("Timed out waiting for A press.")
    exit(0)
}

var seenButtons = Set<String>(["A"])
var ltMin: Float = 1, ltMax: Float = 0
var rtMin: Float = 1, rtMax: Float = 0
var ltSteps = Set<Int>()
var rtSteps = Set<Int>()
var lxMin: Float = 0, lxMax: Float = 0, lyMin: Float = 0, lyMax: Float = 0
var rxMin: Float = 0, rxMax: Float = 0, ryMin: Float = 0, ryMax: Float = 0

func trackBtn(_ name: String, _ btn: GCControllerButtonInput?) {
    btn?.pressedChangedHandler = { _, _, pressed in
        if pressed && !seenButtons.contains(name) {
            seenButtons.insert(name)
            print("  [GC OK] \(name)")
        }
    }
}

trackBtn("A", gp.buttonA)
trackBtn("B", gp.buttonB)
trackBtn("X", gp.buttonX)
trackBtn("Y", gp.buttonY)
trackBtn("LB", gp.leftShoulder)
trackBtn("RB", gp.rightShoulder)
trackBtn("L3", gp.leftThumbstickButton)
trackBtn("R3", gp.rightThumbstickButton)
trackBtn("Menu/Start", gp.buttonMenu)
trackBtn("View/Select", gp.buttonOptions)
trackBtn("Xbox/Home", gp.buttonHome)
trackBtn("D-Up", gp.dpad.up)
trackBtn("D-Down", gp.dpad.down)
trackBtn("D-Left", gp.dpad.left)
trackBtn("D-Right", gp.dpad.right)

print("STARTED! Recording 20s...")
let testEnd = Date(timeIntervalSinceNow: 20.0)
while Date() < testEnd {
    RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.015))
    let lx = gp.leftThumbstick.xAxis.value
    let ly = gp.leftThumbstick.yAxis.value
    let rx = gp.rightThumbstick.xAxis.value
    let ry = gp.rightThumbstick.yAxis.value
    let lt = gp.leftTrigger.value
    let rt = gp.rightTrigger.value
    lxMin = min(lxMin, lx); lxMax = max(lxMax, lx)
    lyMin = min(lyMin, ly); lyMax = max(lyMax, ly)
    rxMin = min(rxMin, rx); rxMax = max(rxMax, rx)
    ryMin = min(ryMin, ry); ryMax = max(ryMax, ry)
    ltMin = min(ltMin, lt); ltMax = max(ltMax, lt)
    rtMin = min(rtMin, rt); rtMax = max(rtMax, rt)
    ltSteps.insert(Int((lt * 100).rounded()))
    rtSteps.insert(Int((rt * 100).rounded()))
}

print("\n=== FULL SUMMARY ===")
let allBtns = ["A","B","X","Y","LB","RB","L3","R3","Menu/Start","View/Select","Xbox/Home","D-Up","D-Down","D-Left","D-Right"]
let missing = allBtns.filter { !seenButtons.contains($0) }
print("GC Buttons OK (\(seenButtons.count)/\(allBtns.count)): \(seenButtons.sorted().joined(separator: ", "))")
if !missing.isEmpty { print("GC Buttons NOT pressed: \(missing.joined(separator: ", "))") }
print("RAW HID: Report 0x01 count=\(rawRep1Count), Report 0x02 (AC Home) events=\(rawRid2Count), Rep01 Btn13(Xbox)=\(rawBtn13Seen)")
print(String(format: "Left Stick  range: X=[%.4f .. %.4f], Y=[%.4f .. %.4f]", lxMin, lxMax, lyMin, lyMax))
print(String(format: "Right Stick range: X=[%.4f .. %.4f], Y=[%.4f .. %.4f]", rxMin, rxMax, ryMin, ryMax))
print(String(format: "RESTING NOW (GC):  L=(%.5f, %.5f) R=(%.5f, %.5f) LT=%.4f RT=%.4f",
             gp.leftThumbstick.xAxis.value, gp.leftThumbstick.yAxis.value,
             gp.rightThumbstick.xAxis.value, gp.rightThumbstick.yAxis.value,
             gp.leftTrigger.value, gp.rightTrigger.value))
if rawLastRep1.count >= 16 {
    let lx = UInt16(rawLastRep1[1]) | (UInt16(rawLastRep1[2]) << 8)
    let ly = UInt16(rawLastRep1[3]) | (UInt16(rawLastRep1[4]) << 8)
    let rx = UInt16(rawLastRep1[5]) | (UInt16(rawLastRep1[6]) << 8)
    let ry = UInt16(rawLastRep1[7]) | (UInt16(rawLastRep1[8]) << 8)
    print(String(format: "RESTING NOW (RAW): LX=0x%04x LY=0x%04x RX=0x%04x RY=0x%04x", lx, ly, rx, ry))
}
print(String(format: "Triggers: LT=[%.3f..%.3f] (%d %% steps), RT=[%.3f..%.3f] (%d %% steps)",
             ltMin, ltMax, ltSteps.count, rtMin, rtMax, rtSteps.count))
if let bat = ctrl.battery {
    print("Battery: \(Int(bat.batteryLevel * 100))% (state=\(bat.batteryState.rawValue))")
}
