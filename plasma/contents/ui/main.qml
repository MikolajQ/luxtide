/*
 * Luxtide on a Plasma panel: the symbol and the level side by side, the way
 * GNOME shows them, where the system tray squeezes both into one square.
 *
 * QML only, talking to the daemon over D-Bus. The daemon pushes its status
 * with the Changed signal, sent only when something visible changes, so the
 * widget runs no timer and polls nothing: GetStatus is asked once, when the
 * daemon appears. Times arrive as instants, so nothing goes stale. The popup
 * is built the first time it opens. Texts follow luxtide/tray.py.
 */
import QtQuick
import QtQuick.Layouts
import org.kde.plasma.plasmoid
import org.kde.plasma.core as PlasmaCore
import org.kde.plasma.components as PC3
import org.kde.kirigami as Kirigami
import org.kde.plasma.workspace.dbus as DBus

PlasmoidItem {
    id: root

    readonly property string service: "io.github.MikolajQ.Luxtide"
    readonly property string objectPath: "/io/github/MikolajQ/Luxtide"
    // "until" values understood by SetLevel and Pause (luxtide/policy.py)
    readonly property int forever: 0
    readonly property int nextPhase: -1
    readonly property int extendMinutes: 15

    // The daemon's status as plain values; {} while it is not running.
    property var status: ({})
    readonly property bool running: watcher.registered
    readonly property bool ready: running && status.level !== undefined && !status.config_error
    readonly property bool keysHold: status.mode === "auto" && (status.keys_level ?? -1) >= 0
    readonly property bool paused: status.mode === "paused"
    readonly property bool manual: status.mode === "override" || keysHold
    // The level on screen: one set with the brightness keys wins.
    readonly property int level: ready ? (status.shown ?? status.level) : -1

    readonly property string headline: {
        const s = status
        if (!running)
            return i18n("Luxtide is not running")
        if (s.config_error)
            return i18n("Settings error")
        if (s.level === undefined)
            return i18n("Starting…")
        const held = keysHold ? s.keys_level : s.level
        const until = (keysHold ? s.keys_until : s.until) || 0
        if (paused)
            return until ? i18n("Paused at %1 % until %2", held, clock(until))
                         : i18n("Paused at %1 %", held)
        if (manual)
            return until ? i18n("Manual %1 % until %2", held, clock(until))
                         : i18n("Manual %1 %", held)
        if (s.mode === "preview")
            return i18n("Trying %1 %", held)
        return i18n("Brightness %1 %", held)
    }

    readonly property var details: {
        const s = status
        if (!running || s.level === undefined && !s.config_error)
            return []
        if (s.config_error)
            return [s.config_error]
        const lines = []
        if (s.mode === "auto" && s.next_change && !keysHold)
            lines.push(i18n("Next: %1 % at %2", s.next_level, clock(s.next_change)))
        if (keysHold && !s.keys_all)
            lines.push(i18n("Other displays: %1 %", s.level))
        if (s.weather_enabled && s.weather_blocked) {
            lines.push(i18n("Weather off: set your location"))
        } else if (s.weather_enabled && s.cloud >= 0) {
            const change = Math.round((s.factor - 1) * 100)
            lines.push(i18n("Cloud cover %1 %", Math.round(s.cloud))
                       + (change ? ", " + (change > 0 ? "+" : "") + change + " %" : ""))
        } else if (s.weather_enabled && s.weather_error) {
            lines.push(i18n("Weather unavailable"))
        }
        if (s.sunrise && s.sunset)
            lines.push(i18n("Sunrise %1, sunset %2", clock(s.sunrise), clock(s.sunset)))
        const failed = (s.outputs || []).filter(o => o.state === "failed").map(o => o.label)
        if (failed.length)
            lines.push(i18n("Not responding: %1", failed.join(", ")))
        return lines
    }

    // Adwaita's symbols, as the tray draws them: GTK 4 brings them along,
    // and Breeze lacks several of the names.
    readonly property string symbol: {
        const s = status
        let name = "status/display-brightness"
        if (s.config_error)
            name = "status/dialog-warning"
        else if (paused)
            name = "actions/media-playback-pause"
        else if (!manual && s.phase === "night")
            name = "status/weather-clear-night"
        else if (!manual && s.phase === "day")
            name = (s.factor ?? 1) < 0.95 ? "status/weather-few-clouds" : "status/weather-clear"
        else if (!manual && s.phase === "dawn")
            name = "status/daytime-sunrise"
        else if (!manual && s.phase === "dusk")
            name = "status/daytime-sunset"
        return "file:///usr/share/icons/Adwaita/symbolic/" + name + "-symbolic.svg"
    }

    Plasmoid.icon: "display-brightness-symbolic"
    toolTipMainText: headline
    toolTipSubText: details.join("\n")

    // --- D-Bus -------------------------------------------------------------

    DBus.DBusServiceWatcher {
        id: watcher
        busType: DBus.BusType.Session
        watchedService: root.service
        onRegisteredChanged: root.refresh()
    }

    DBus.SignalWatcher {
        busType: DBus.BusType.Session
        service: root.service
        path: root.objectPath
        iface: root.service
        function dbusChanged(status) {
            root.status = root.plain(status)
        }
    }

    Component.onCompleted: refresh()

    function refresh() {
        if (!watcher.registered)
            root.status = {}
        else
            call("GetStatus", [], "", reply => root.status = plain(reply.value))
    }

    function call(member, args, signature, done) {
        DBus.SessionBus.asyncCall({service: service, path: objectPath, iface: service,
                                   member: member, arguments: args, signature: signature},
                                  done || (() => {}),
                                  reply => console.warn("luxtide:", member, reply.error.message))
    }

    // The bus hands dictionaries and lists over as Qt references, and
    // numbers and strings boxed ({value: 5}); turn them into plain values
    // once here rather than at every use. No key of the status is called
    // "value" or "length".
    function plain(x) {
        if (x === null || typeof x !== "object")
            return x
        if (typeof x.length === "number")
            return Array.from(x, plain)
        if ("value" in x)
            return x.value
        const out = {}
        for (const key in x)
            out[key] = plain(x[key])
        return out
    }

    function setLevel(value) { call("SetLevel", [value, nextPhase], "(ix)") }
    function step(direction) { call("Step", [direction], "(i)") }
    function pauseUntil(until) { call("Pause", [until], "(x)") }
    function pauseFor(minutes) { pauseUntil(Math.floor(Date.now() / 1000) + minutes * 60) }
    function resume() { call("Resume", [], "") }
    function openSettings(page) {
        call("OpenSettings", [page], "(s)")
        expanded = false
    }
    // Middle click, as on the tray icon: between the schedule and a pause.
    function togglePause() {
        if (paused || status.mode === "override")
            resume()
        else
            pauseUntil(forever)
    }
    function startDaemon() {
        DBus.SessionBus.asyncCall({service: "org.freedesktop.systemd1", path: "/org/freedesktop/systemd1",
                                   iface: "org.freedesktop.systemd1.Manager", member: "StartUnit",
                                   arguments: ["luxtide.service", "replace"], signature: "(ss)"},
                                  () => {}, reply => console.warn("luxtide: start:", reply.error.message))
    }

    function clock(seconds) { return Qt.formatTime(new Date(seconds * 1000), "hh:mm") }
    function duration(minutes) {
        if (minutes < 60)
            return i18np("1 minute", "%1 minutes", minutes)
        const hours = Math.floor(minutes / 60), rest = minutes % 60
        return rest ? i18n("%1 h %2 min", hours, rest) : i18np("1 hour", "%1 hours", hours)
    }

    // --- on the panel ------------------------------------------------------

    compactRepresentation: MouseArea {
        id: compact

        readonly property bool vertical: Plasmoid.formFactor === PlasmaCore.Types.Vertical
        property bool wasExpanded: false
        property int wheelDelta: 0

        Layout.minimumWidth: vertical ? 0 : content.implicitWidth
        Layout.preferredWidth: Layout.minimumWidth
        Layout.minimumHeight: vertical ? content.implicitHeight : 0
        Layout.preferredHeight: Layout.minimumHeight

        hoverEnabled: true
        acceptedButtons: Qt.LeftButton | Qt.MiddleButton
        onPressed: wasExpanded = root.expanded
        onClicked: mouse => {
            if (mouse.button === Qt.MiddleButton)
                root.togglePause()
            else
                root.expanded = !wasExpanded
        }
        // One step per notch; touchpads add up their small deltas.
        onWheel: wheel => {
            if (!root.ready)
                return
            const delta = wheel.angleDelta.y || -wheel.angleDelta.x
            wheelDelta += wheel.inverted ? -delta : delta
            while (Math.abs(wheelDelta) >= 120) {
                const direction = wheelDelta > 0 ? 1 : -1
                wheelDelta -= direction * 120
                root.step(direction)
            }
        }

        GridLayout {
            id: content
            anchors.centerIn: parent
            flow: compact.vertical ? GridLayout.TopToBottom : GridLayout.LeftToRight
            rowSpacing: 0
            columnSpacing: Kirigami.Units.smallSpacing

            Kirigami.Icon {
                Layout.alignment: Qt.AlignCenter
                implicitWidth: Kirigami.Units.iconSizes.smallMedium
                implicitHeight: Kirigami.Units.iconSizes.smallMedium
                source: root.symbol
                isMask: true
                color: Kirigami.Theme.textColor
                active: compact.containsMouse
                opacity: root.running ? 1 : 0.5
            }
            PC3.Label {
                Layout.alignment: Qt.AlignCenter
                visible: root.level >= 0 && root.status.show_level === true
                text: root.level + "%"
                font.pointSize: compact.vertical ? Kirigami.Theme.smallFont.pointSize
                                                 : Kirigami.Theme.defaultFont.pointSize
                font.features: { "tnum": 1 }     // digits of one width: no jitter
            }
        }
    }

    // --- the popup ---------------------------------------------------------

    fullRepresentation: ColumnLayout {
        Layout.minimumWidth: Kirigami.Units.gridUnit * 16
        Layout.preferredWidth: Kirigami.Units.gridUnit * 19
        Layout.minimumHeight: implicitHeight
        Layout.maximumHeight: implicitHeight
        spacing: Kirigami.Units.smallSpacing

        RowLayout {
            spacing: Kirigami.Units.smallSpacing
            Kirigami.Icon {
                implicitWidth: Kirigami.Units.iconSizes.medium
                implicitHeight: Kirigami.Units.iconSizes.medium
                source: root.symbol
                isMask: true
                color: Kirigami.Theme.textColor
            }
            Kirigami.Heading {
                Layout.fillWidth: true
                level: 3
                text: root.headline
                wrapMode: Text.Wrap
            }
            PC3.ToolButton {
                visible: root.running
                icon.name: "configure"
                display: PC3.AbstractButton.IconOnly
                text: i18n("Settings…")
                PC3.ToolTip.text: text
                PC3.ToolTip.visible: hovered
                onClicked: root.openSettings("")
            }
        }

        Repeater {
            model: root.details
            PC3.Label {
                Layout.fillWidth: true
                text: modelData
                wrapMode: Text.Wrap
                opacity: 0.7
            }
        }

        PC3.Button {
            visible: !root.running
            text: i18n("Start Luxtide")
            icon.name: "media-playback-start"
            onClicked: root.startDaemon()
        }
        PC3.Button {
            visible: root.running && !!root.status.config_error
            text: i18n("Open settings…")
            onClicked: root.openSettings("")
        }

        RowLayout {
            visible: root.ready
            Layout.topMargin: Kirigami.Units.smallSpacing
            PC3.Slider {
                id: slider
                Layout.fillWidth: true
                from: 1
                to: 100
                stepSize: 1
                // Sent when let go: every value on the way would be a write
                // to the monitors.
                onPressedChanged: if (!pressed) commit()
                onMoved: if (!pressed) commit()
                function commit() {
                    if (Math.round(value) !== root.level)
                        root.setLevel(Math.round(value))
                }
                Binding on value {
                    when: !slider.pressed
                    value: Math.max(1, root.level)
                    restoreMode: Binding.RestoreNone
                }
            }
            PC3.Label {
                Layout.minimumWidth: widest.width
                horizontalAlignment: Text.AlignRight
                text: Math.round(slider.value) + "%"
                font.features: { "tnum": 1 }
                TextMetrics { id: widest; text: "100%"; font.features: { "tnum": 1 } }
            }
        }

        Flow {
            visible: root.ready && (root.manual || root.paused || root.status.location_source === "timezone")
            Layout.fillWidth: true
            spacing: Kirigami.Units.smallSpacing
            PC3.Button {
                visible: root.manual
                text: i18n("Back to schedule")
                onClicked: root.resume()
            }
            PC3.Button {
                visible: root.paused
                text: i18n("Resume now")
                icon.name: "media-playback-start"
                onClicked: root.resume()
            }
            PC3.Button {
                visible: root.paused && root.status.until > 0
                text: i18n("Extend pause by %1 min", root.extendMinutes)
                onClicked: root.pauseUntil(root.status.until + root.extendMinutes * 60)
            }
            PC3.Button {
                visible: root.status.location_source === "timezone"
                text: i18n("Set your location…")
                onClicked: root.openSettings("locate")
            }
        }

        Kirigami.Heading {
            visible: root.ready
            Layout.topMargin: Kirigami.Units.smallSpacing
            level: 5
            text: root.paused ? i18n("Change pause") : i18n("Pause")
        }
        Flow {
            visible: root.ready
            Layout.fillWidth: true
            spacing: Kirigami.Units.smallSpacing
            Repeater {
                model: root.status.pause_presets || [15, 30, 60, 120]
                PC3.Button {
                    text: root.duration(modelData)
                    onClicked: root.pauseFor(modelData)
                }
            }
            PC3.Button {
                text: root.status.next_phase ? i18n("Until %1", root.clock(root.status.next_phase))
                                             : i18n("Until the next phase")
                onClicked: root.pauseUntil(root.nextPhase)
            }
            PC3.Button {
                text: i18n("Until resumed")
                onClicked: root.pauseUntil(root.forever)
            }
            PC3.Button {
                text: i18n("Custom…")
                onClicked: root.openSettings("pause")
            }
        }
    }
}
