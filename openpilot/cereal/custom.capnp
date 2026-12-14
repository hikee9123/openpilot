using Cxx = import "/include/c++.capnp";
$Cxx.namespace("cereal");

@0xb526ba661d550a59;

# custom.capnp: a home for empty structs reserved for custom forks
# These structs are guaranteed to remain reserved and empty in mainline
# cereal, so use these if you want custom events in your fork.

# DO rename the structs
# DON'T change the identifier (e.g. @0x81c2f05a394cf4af)

struct CustomReserved0 @0x81c2f05a394cf4af {
}

struct CustomReserved1 @0xaedffd8f31e7b55d {
}

struct CustomReserved2 @0xf35cc4560bbf6ec2 {
}

struct UICustom @0xda96579883444c35 {
  # Preserve the old pointer layout without publishing any control settings.
  struct Reserved {}
  reserved @0 :Reserved;
  userInterface @1 :UserInterface;

  struct UserInterface {
    cmdIdx @0 :Int16;
    showDebugMessage @1 :Int16;
    showCarTracking @2 :Int16;
    tpms @3 :Int16;
    debug @4 :Int16;
    kegman @5 :Int16;
    kegmanCPU @6 :Int16;
    kegmanBattery @7 :Int16;
    kegmanGPS @8 :Int16;
    kegmanAngle @9 :Int16;
    kegmanEngine @10 :Int16;
    kegmanDistance @11 :Int16;
    kegmanSpeed @12 :Int16;
    kegmanLag @13 :Int16;
    autoScreenOff @14 :Int16;
    brightness @15 :Int16;
    kegmanGPULoad @16 :Int16;
    dualCameraView @17 :Bool;
    pedalColors @18 :Bool;
    screenOffAfterFade @19 :Bool;
    reserved20 @20 :UInt16;  # Retired minute field. Never decode old values as seconds.
    brakeLights @21 :Bool;
    stockSccDisplay @22 :Bool;
    powerOffSeconds @23 :UInt16;
    departureChime @24 :UInt8;  # 0 silent, 1 lead moved, 2 predicted motion, 3 observed signal change
    departureVolume @25 :UInt8;
  }
}

# Receive-only dashboard snapshot. Negative measurements mean unavailable, including at startup.
struct VehicleDisplay @0x80ae746ee2596b11 {
  platform @0 :Text;
  canFd @1 :Bool;
  electric @2 :Bool;
  pressureFL @3 :Float32 = -1;  # psi, in vehicle coordinates
  pressureFR @4 :Float32 = -1;
  pressureRL @5 :Float32 = -1;
  pressureRR @6 :Float32 = -1;
  brakeLight @7 :Int8 = -1;    # 0 off, 1 on
  brakeLevel @8 :Float32 = -1; # normalized display intensity
  gasLevel @9 :Float32 = -1;
  engineRpm @10 :Float32 = -1;
  gearStep @11 :Int8 = -1;
  stockScc @12 :Bool;
  leadDistance @13 :Float32 = -1;  # m, only with a valid stock target
  gapSet @14 :Int8 = -1;
  trace1 @15 :Text;
  trace2 @16 :Text;
  trace3 @17 :Text;
}

struct TrafficLight @0xa5cd762cd951a455 {
  captureMonoTime @0 :UInt64;
  frameId @1 :UInt32;
  light @2 :UInt8;  # 0 uncertain, 1 red, 2 green, 3 yellow, 4 left
  score @3 :Float32;
  x @4 :Float32;  # normalized narrow-camera box center and size
  y @5 :Float32;
  width @6 :Float32;
  height @7 :Float32;
  redSince @8 :UInt64;
  changed @9 :Bool;
  inferenceMs @10 :Float32;
  tiny @11 :Bool;
}

struct RearLampPredictions @0xf98d843bfd7004a3 {
  captureMonoTime @0 :UInt64;
  frameId @1 :UInt32;
  model @2 :Text;
  boxes @3 :List(Box);
  struct Box {
    x @0 :Float32;  # normalized center in the narrow frame
    y @1 :Float32;
    width @2 :Float32;
    height @3 :Float32;
    score @4 :Float32;
    state @5 :UInt8;  # brake 0 off, 1 on. turn 0 right, 1 left, 2 off
  }
}

struct CustomReserved7 @0xb86e6369214c01c8 {
}

struct CustomReserved8 @0xf416ec09499d9d19 {
}

struct CustomReserved9 @0xa1680744031fdb2d {
}

struct CustomReserved10 @0xcb9fd56c7057593a {
}

struct CustomReserved11 @0xc2243c65e0340384 {
}

struct CustomReserved12 @0x9ccdc8676701b412 {
}

struct CustomReserved13 @0xcd96dafb67a082d0 {
}

struct CustomReserved14 @0xb057204d7deadf3f {
}

struct CustomReserved15 @0xbd443b539493bc68 {
}

struct CustomReserved16 @0xfc6241ed8877b611 {
}

struct CustomReserved17 @0xa30662f84033036c {
}

struct CustomReserved18 @0xc86a3d38d13eb3ef {
}

struct CustomReserved19 @0xa4f1eb3323f5f582 {
}
