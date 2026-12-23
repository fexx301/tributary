// Runs Linux servers with KVM on a Mac (M3 or later, macOS 15 or later), each with processors of its own.
// Each has two cards: the Mac's shared network, for the way out, which keeps servers apart, and a switch of our own
// between them, whose card has the same address with 01 for its fifth byte.
// servers NAME:CPUS:GIB:MAC ...   reads NAME.raw and NAME.iso here, writes NAME.log, ends them all on SIGTERM.
import Foundation
import Virtualization

setvbuf(stdout, nil, _IONBF, 0)
guard VZGenericPlatformConfiguration.isNestedVirtualizationSupported else { fatalError("this Mac runs no machine inside a machine") }
var running: [VZVirtualMachine] = []

/// A switch: a frame goes to the port its address was last seen on, or to every other port.
final class Switch: @unchecked Sendable {
    private var ports: [Int32] = [], seen: [UInt64: Int32] = [:]
    private var lock = os_unfair_lock()
    func port() -> FileHandle {
        var pair: [Int32] = [0, 0]
        guard socketpair(AF_UNIX, SOCK_DGRAM, 0, &pair) == 0 else { fatalError("socketpair") }
        for end in pair {
            var send: Int32 = 1 << 20, receive: Int32 = 4 << 20
            setsockopt(end, SOL_SOCKET, SO_SNDBUF, &send, 4)
            setsockopt(end, SOL_SOCKET, SO_RCVBUF, &receive, 4)
        }
        ports.append(pair[0])
        return FileHandle(fileDescriptor: pair[1], closeOnDealloc: false)
    }
    func run() { for port in ports { Thread.detachNewThread { self.carry(from: port) } } }
    private func carry(from: Int32) {
        let frame = UnsafeMutableRawPointer.allocate(byteCount: 65536, alignment: 16)
        func address(_ at: Int) -> UInt64 { (0..<6).reduce(0) { $0 << 8 | UInt64(frame.load(fromByteOffset: at + $1, as: UInt8.self)) } }
        while true {
            let n = read(from, frame, 65536)
            if n < 14 { if n < 0 && errno != EINTR { return }; continue }
            os_unfair_lock_lock(&lock)
            seen[address(6)] = from
            let to = seen[address(0)]
            os_unfair_lock_unlock(&lock)
            for port in to.map({ [$0] }) ?? ports where port != from {
                while write(port, frame, n) < 0 && errno == ENOBUFS { usleep(20) } // full: wait, as a cable would push back
            }
        }
    }
}
let between = Switch()
for argument in CommandLine.arguments.dropFirst() {
    let part = argument.split(separator: ":", maxSplits: 3).map(String.init)
    let name = part[0], here = URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
    let c = VZVirtualMachineConfiguration()
    c.cpuCount = Int(part[1])!
    c.memorySize = UInt64(part[2])! << 30
    let platform = VZGenericPlatformConfiguration()
    platform.isNestedVirtualizationEnabled = true
    c.platform = platform
    let boot = VZEFIBootLoader()
    boot.variableStore = try VZEFIVariableStore(creatingVariableStoreAt: here.appending(path: "\(name).efi"), options: .allowOverwrite)
    c.bootLoader = boot
    c.storageDevices = try [("raw", false), ("iso", true)].map { kind, readOnly in
        VZVirtioBlockDeviceConfiguration(attachment: try VZDiskImageStorageDeviceAttachment(
            url: here.appending(path: "\(name).\(kind)"), readOnly: readOnly, cachingMode: .cached, synchronizationMode: .none))
    }
    let net = VZVirtioNetworkDeviceConfiguration()
    net.attachment = VZNATNetworkDeviceAttachment()
    net.macAddress = VZMACAddress(string: part[3])!
    let inner = VZVirtioNetworkDeviceConfiguration()
    inner.attachment = VZFileHandleNetworkDeviceAttachment(fileHandle: between.port())
    var bytes = part[3].split(separator: ":")
    bytes[4] = "01"
    inner.macAddress = VZMACAddress(string: bytes.joined(separator: ":"))!
    c.networkDevices = [net, inner]
    c.entropyDevices = [VZVirtioEntropyDeviceConfiguration()]
    let log = here.appending(path: "\(name).log")
    FileManager.default.createFile(atPath: log.path, contents: nil)
    let serial = VZVirtioConsoleDeviceSerialPortConfiguration()
    serial.attachment = VZFileHandleSerialPortAttachment(fileHandleForReading: nil, fileHandleForWriting: try FileHandle(forWritingTo: log))
    c.serialPorts = [serial]
    try c.validate()
    let machine = VZVirtualMachine(configuration: c)
    machine.start { print(name, $0) }
    running.append(machine)
}
between.run()
signal(SIGTERM, SIG_IGN)
let ending = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
ending.setEventHandler { exit(0) }
ending.resume()
dispatchMain()
