// Runs Linux servers with KVM on a Mac (M3 or later, macOS 15 or later), each with processors of its own.
// servers NAME:CPUS:GIB:MAC ...   reads NAME.raw and NAME.iso here, writes NAME.log, ends them all on SIGTERM.
import Foundation
import Virtualization

setvbuf(stdout, nil, _IONBF, 0)
guard VZGenericPlatformConfiguration.isNestedVirtualizationSupported else { fatalError("this Mac runs no machine inside a machine") }
var running: [VZVirtualMachine] = []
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
    c.networkDevices = [net]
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
signal(SIGTERM, SIG_IGN)
let ending = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
ending.setEventHandler { exit(0) }
ending.resume()
dispatchMain()
