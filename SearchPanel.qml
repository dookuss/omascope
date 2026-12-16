import QtQuick
import QtQuick.Controls as Controls
import QtQuick.Layouts
import Quickshell.Io
import qs.Commons as Commons
import qs.Ui as Ui

Ui.Panel {
  id: root
  moduleName: "io.github.dookuss.omascope"
  manageIpc: false

  Commons.Translations {
    id: strings
    directory: Qt.resolvedUrl("i18n")
  }

  property Item anchorItem: null
  property Item hostWidget: null
  readonly property color foreground: Commons.Color.popups.text
  readonly property color mutedText: Qt.rgba(foreground.r, foreground.g, foreground.b, 0.58)
  readonly property color accent: Commons.Color.accent
  readonly property color urgent: Commons.Color.urgent
  readonly property string fontFamily: bar ? bar.fontFamily : Commons.Style.font.family

  property string page: "scopes"
  property bool remote: false
  property bool ready: false
  property bool explicitScopes: false
  property bool showRaw: false
  property var revision: null
  property var repos: []
  property var capabilities: ({git: true, documents: true, ocr: true, health: false, clipboard: false})
  property var activity: []
  property string filterQuery: ""
  property string savedText: ""
  property string draft: ""
  property string configPath: "~/.config/omascope/config.json"
  property string localExample: ""
  property string remoteExample: ""
  property string message: ""
  property bool hasError: false
  property string actionKind: "status"
  property bool copied: false

  readonly property bool dirty: ready && draft !== savedText
  readonly property int enabledCount: explicitScopes ? (savedText === "" ? 0 : savedText.split("\n").length) : 0
  readonly property bool hasActiveAccess: ready && (!explicitScopes || enabledCount > 0)
  readonly property string trimmedFilter: filterQuery.trim()
  readonly property bool canAddPath: trimmedFilter.startsWith("/") || trimmedFilter.startsWith("~/")
  readonly property string helper: decodeURIComponent(Qt.resolvedUrl("scripts/scope-config.py").toString().slice(7))

  readonly property string heroMeta: {
    if (!ready) return operation.running ? strings.t("status.reading") : strings.t("status.unavailable")
    if (!explicitScopes) return strings.t("status.defaultHome")
    if (enabledCount === 0) return strings.t("status.off")
    return strings.tn("status.activeFolders", enabledCount).arg(Commons.I18n.formatNumber(enabledCount))
  }

  readonly property var visibleRepos: {
    const query = trimmedFilter.toLowerCase()
    if (!Array.isArray(repos)) return []
    if (query === "") return repos
    return repos.filter(item =>
      item.name.toLowerCase().indexOf(query) !== -1 ||
      item.path.toLowerCase().indexOf(query) !== -1
    )
  }

  function open() {
    controller.show()
    if (!dirty && !operation.running) runAction("status", null)
  }

  function runAction(kind, payload) {
    if (operation.running) return
    actionKind = kind
    message = ""
    hasError = false
    const cmd = ["python3", "-B", helper, kind]
    if (payload !== null) cmd.push(JSON.stringify(payload))
    operation.command = cmd
    operation.running = true
    watchdog.restart()
  }

  function saveRaw() {
    runAction("save", {roots: draft.split("\n").filter(line => line !== ""), revision: revision})
  }

  function toggleRepo(path, nextEnabled) {
    runAction("toggle", {path: path, enabled: nextEnabled, revision: revision})
  }

  function addCustomFolder(path) {
    runAction("add-custom", {path: path, revision: revision})
  }

  function clearAll() {
    runAction("clear", {revision: revision})
  }

  function toggleCapability(key, nextEnabled) {
    runAction("set-capability", {key: key, enabled: nextEnabled})
  }

  function clearActivity() {
    runAction("clear-activity", null)
  }

  function syncHostBadge(explicitFlag, count, errorFlag) {
    if (hostWidget && hostWidget.updateSummary) {
      hostWidget.updateSummary(explicitFlag, count, errorFlag)
    }
  }

  function finish(output) {
    watchdog.stop()
    try {
      const result = JSON.parse(output)
      configPath = result.path
      localExample = result.local
      remoteExample = result.ssh
      if (result.error) {
        if (actionKind === "status") {
          ready = false
          syncHostBadge(false, 0, true)
        }
        hasError = true
        message = result.error
        return
      }
      revision = result.revision
      explicitScopes = Boolean(result.explicit)
      repos = Array.isArray(result.repos) ? result.repos : []
      if (result.capabilities && typeof result.capabilities === "object") capabilities = result.capabilities
      activity = Array.isArray(result.activity) ? result.activity : []
      savedText = Array.isArray(result.roots) ? result.roots.join("\n") : ""
      draft = savedText
      ready = true
      syncHostBadge(explicitScopes, Array.isArray(result.roots) ? result.roots.length : 0, false)
      if (actionKind === "add-custom") {
        filterQuery = ""
        filterField.text = ""
        message = "Added and enabled live."
      } else if (actionKind === "toggle") {
        message = "Scopes updated live."
      } else if (actionKind === "set-capability") {
        message = "Capability updated live."
      } else if (actionKind === "clear-activity") {
        message = "Activity cleared."
      } else if (actionKind === "clear") {
        message = "All folders locked (Off)."
      } else if (actionKind === "save") {
        message = "Raw scopes saved live."
      }
    } catch (error) {
      if (actionKind === "status") {
        ready = false
        syncHostBadge(false, 0, true)
      }
      hasError = true
      message = "Could not read scope helper. Check python3."
    }
  }

  function showPage(next) {
    page = next
    copied = false
    body.contentY = 0
  }

  Process {
    id: operation
    stdout: StdioCollector { id: response; waitForEnd: true }
    onExited: root.finish(response.text)
  }

  Timer {
    id: watchdog
    interval: 10000
    onTriggered: {
      if (operation.running) operation.running = false
      if (root.actionKind === "status") root.ready = false
      root.hasError = true
      root.message = "Scope helper timed out. Reload to retry."
    }
  }

  component CopyText: Text {
    color: root.foreground
    font.family: root.fontFamily
    font.pixelSize: Commons.Style.font.body
    textFormat: Text.PlainText
    wrapMode: Text.Wrap
  }

  component TabButton: Ui.Button {
    focusable: true
    bordered: false
    foreground: root.foreground
    accent: root.accent
    fontFamily: root.fontFamily
  }

  component GhostButton: Ui.Button {
    focusable: true
    bordered: false
    foreground: root.foreground
    accent: root.accent
    fontFamily: root.fontFamily
    fontSize: Commons.Style.font.caption
  }

  component Editor: Controls.TextArea {
    font.family: root.fontFamily
    font.pixelSize: Commons.Style.font.caption
    color: root.foreground
    selectionColor: Commons.Style.selectionFillFor(root.foreground, root.accent)
    selectByMouse: true
    textFormat: TextEdit.PlainText
    wrapMode: TextEdit.Wrap
  }

  // Native borderless row: transparent at rest, soft CursorSurface highlight on hover.
  component ToggleRow: Ui.CursorSurface {
    id: row
    property string icon: ""
    property string label: ""
    property string subtitle: ""
    property bool checked: false
    property bool blocked: false
    property bool interactiveRow: true

    signal triggered()

    foreground: root.foreground
    accent: root.accent
    bordered: false
    hasCursor: rowMouse.containsMouse && row.interactiveRow
    current: row.checked && !row.blocked
    opacity: row.blocked ? 0.45 : 1.0
    implicitHeight: Math.max(Commons.Style.space(36), rowInner.implicitHeight + Commons.Style.space(12))

    RowLayout {
      id: rowInner
      anchors.left: parent.left
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      anchors.leftMargin: Commons.Style.space(10)
      anchors.rightMargin: Commons.Style.space(10)
      spacing: Commons.Style.space(10)

      Text {
        visible: row.icon !== ""
        textFormat: Text.PlainText
        text: row.icon
        color: row.checked && !row.blocked ? root.accent : root.mutedText
        font.family: root.fontFamily
        font.pixelSize: Commons.Style.font.icon
        Layout.alignment: Qt.AlignVCenter
      }

      ColumnLayout {
        Layout.fillWidth: true
        spacing: Commons.Style.space(1)

        Text {
          Layout.fillWidth: true
          textFormat: Text.PlainText
          text: row.label
          color: root.foreground
          font.family: root.fontFamily
          font.pixelSize: Commons.Style.font.body
          font.bold: row.checked
          elide: Text.ElideRight
        }

        Text {
          Layout.fillWidth: true
          visible: row.subtitle !== ""
          textFormat: Text.PlainText
          text: row.subtitle
          color: root.mutedText
          font.family: root.fontFamily
          font.pixelSize: Commons.Style.font.caption
          elide: Text.ElideRight
        }
      }

      Ui.ToggleSwitch {
        checked: row.checked
        interactive: false
        trackHeight: Commons.Style.space(18)
        foreground: root.foreground
        accent: root.accent
        Layout.alignment: Qt.AlignVCenter
      }
    }

    MouseArea {
      id: rowMouse
      anchors.fill: parent
      hoverEnabled: true
      enabled: row.interactiveRow
      cursorShape: row.blocked ? Qt.ForbiddenCursor : Qt.PointingHandCursor
      onClicked: row.triggered()
    }
  }

  Ui.KeyboardPanel {
    id: popup
    anchorItem: root.anchorItem
    owner: root.hostWidget || root
    bar: root.bar
    open: root.opened
    focusTarget: scopesTab
    contentWidth: fittedContentWidth(Commons.Style.space(420))
    contentHeight: fittedContentHeight(contents.implicitHeight + bodyContent.implicitHeight, Commons.Style.space(540))

    ColumnLayout {
      id: contents
      anchors.fill: parent
      spacing: Commons.Style.space(10)
      Keys.onEscapePressed: root.close()

      // Native Omarchy PanelHero: icon + title + uppercase status meta + quick icon actions
      Ui.PanelHero {
        Layout.fillWidth: true
        title: strings.t("panel.title")
        meta: root.heroMeta
        foreground: root.foreground
        fontFamily: root.fontFamily
        iconComponent: Component {
          Text {
            textFormat: Text.PlainText
            text: "󰍉"
            color: root.hasError ? root.urgent : (root.hasActiveAccess ? root.accent : root.mutedText)
            font.family: root.fontFamily
            font.pixelSize: Commons.Style.font.display
          }
        }
        trailingControl: Component {
          Row {
            spacing: Commons.Style.space(4)
            Ui.PanelActionButton {
              iconText: "󰑓"
              tooltipText: root.dirty ? strings.t("scopes.discardReload") : strings.t("scopes.reload")
              foreground: root.foreground
              fontFamily: root.fontFamily
              enabled: !operation.running
              onClicked: root.runAction("status", null)
            }
            Ui.PanelActionButton {
              iconText: "󰐥"
              tooltipText: strings.t("scopes.offKill")
              foreground: root.hasActiveAccess ? root.foreground : root.mutedText
              hoverColor: root.urgent
              fontFamily: root.fontFamily
              enabled: root.ready && !operation.running && root.hasActiveAccess
              onClicked: root.clearAll()
            }
          }
        }
      }

      // Sleek borderless segmented tabs
      RowLayout {
        Layout.fillWidth: true
        spacing: Commons.Style.space(4)
        TabButton {
          id: scopesTab
          Layout.fillWidth: true
          text: strings.t("tab.scopes")
          selected: root.page === "scopes"
          onClicked: root.showPage("scopes")
        }
        TabButton {
          Layout.fillWidth: true
          text: strings.t("tab.tools")
          selected: root.page === "tools"
          onClicked: root.showPage("tools")
        }
        TabButton {
          Layout.fillWidth: true
          text: strings.t("tab.connect")
          selected: root.page === "connect"
          onClicked: root.showPage("connect")
        }
      }

      Ui.PanelSeparator {
        Layout.fillWidth: true
        foreground: root.foreground
      }

      Flickable {
        id: body
        Layout.fillWidth: true
        Layout.fillHeight: true
        Layout.minimumHeight: 0
        clip: true
        contentWidth: width
        contentHeight: bodyContent.implicitHeight
        boundsBehavior: Flickable.StopAtBounds
        Controls.ScrollBar.vertical: Controls.ScrollBar {}

        ColumnLayout {
          id: bodyContent
          width: body.width - Commons.Style.space(6)
          spacing: Commons.Style.space(8)

          // === TAB 1: SCOPES ===
          ColumnLayout {
            Layout.fillWidth: true
            visible: root.page === "scopes"
            spacing: Commons.Style.space(8)

            RowLayout {
              Layout.fillWidth: true
              visible: root.ready
              spacing: Commons.Style.space(6)
              Ui.TextField {
                id: filterField
                Layout.fillWidth: true
                foreground: root.foreground
                accent: root.accent
                verticalPadding: Commons.Style.space(5)
                placeholderText: strings.t("scopes.filterPlaceholder")
                enabled: !operation.running
                onTextChanged: root.filterQuery = text
                onAccepted: if (root.canAddPath && !operation.running) root.addCustomFolder(root.trimmedFilter)
              }
              TabButton {
                visible: root.canAddPath
                text: strings.t("scopes.add")
                selected: true
                enabled: !operation.running
                onClicked: root.addCustomFolder(root.trimmedFilter)
              }
            }

            RowLayout {
              Layout.fillWidth: true
              visible: root.ready
              spacing: Commons.Style.space(4)
              Ui.PanelSectionHeader {
                Layout.fillWidth: true
                foreground: root.foreground
                fontFamily: root.fontFamily
                text: strings.t("scopes.sectionHeader")
              }
              GhostButton {
                text: root.showRaw ? strings.t("scopes.hideRaw") : strings.t("scopes.rawList")
                selected: root.showRaw
                enabled: !operation.running
                onClicked: root.showRaw = !root.showRaw
              }
            }

            ColumnLayout {
              Layout.fillWidth: true
              visible: root.ready
              spacing: Commons.Style.space(2)

              Repeater {
                model: root.visibleRepos
                delegate: ToggleRow {
                  required property var modelData
                  Layout.fillWidth: true
                  icon: modelData.blocked ? "󰌾" : (modelData.isGit ? "󰊢" : "󰉋")
                  label: modelData.name
                  subtitle: modelData.blocked
                    ? strings.t("scopes.excludedPolicy")
                    : (modelData.source === "custom" ? modelData.path : "")
                  checked: Boolean(modelData.enabled)
                  blocked: Boolean(modelData.blocked)
                  interactiveRow: !operation.running
                  onTriggered: {
                    if (modelData.blocked) {
                      root.hasError = true
                      root.message = strings.t("scopes.excludedPolicy") + ": " + modelData.name
                      return
                    }
                    root.toggleRepo(modelData.path, !Boolean(modelData.enabled))
                  }
                }
              }

              CopyText {
                Layout.fillWidth: true
                visible: root.visibleRepos.length === 0
                color: root.mutedText
                font.pixelSize: Commons.Style.font.caption
                text: root.trimmedFilter !== ""
                  ? (root.canAddPath ? strings.t("scopes.emptyAddHint") : strings.t("scopes.emptyNoMatch"))
                  : strings.t("scopes.emptyNone")
              }
            }

            Ui.PanelSeparator {
              Layout.fillWidth: true
              visible: root.ready && root.showRaw
              foreground: root.foreground
            }

            ColumnLayout {
              Layout.fillWidth: true
              visible: root.ready && root.showRaw
              spacing: Commons.Style.space(6)

              CopyText {
                Layout.fillWidth: true
                color: root.mutedText
                font.pixelSize: Commons.Style.font.caption
                text: strings.t("scopes.rawHint")
              }
              Controls.ScrollView {
                Layout.fillWidth: true
                Layout.preferredHeight: Commons.Style.space(100)
                contentWidth: availableWidth
                background: Rectangle {
                  radius: Commons.Style.cornerRadius
                  color: Commons.Style.controlFill(scopeEditor.activeFocus, false, root.foreground, root.accent)
                  border.color: scopeEditor.activeFocus
                    ? root.accent
                    : Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.2)
                }
                Editor {
                  id: scopeEditor
                  text: root.draft
                  padding: Commons.Style.space(6)
                  Accessible.name: "Search folder paths"
                  readOnly: operation.running
                  background: null
                  onTextChanged: if (activeFocus) root.draft = text
                }
              }
              TabButton {
                Layout.fillWidth: true
                text: strings.t("scopes.saveRaw")
                selected: root.dirty
                enabled: root.dirty && !operation.running
                onClicked: root.saveRaw()
              }
            }
          }

          // === TAB 2: TOOLS ===
          ColumnLayout {
            Layout.fillWidth: true
            visible: root.page === "tools"
            spacing: Commons.Style.space(8)

            Ui.PanelSectionHeader {
              Layout.fillWidth: true
              foreground: root.foreground
              fontFamily: root.fontFamily
              text: strings.t("tools.sectionHeader")
            }

            ColumnLayout {
              Layout.fillWidth: true
              spacing: Commons.Style.space(2)

              ToggleRow {
                Layout.fillWidth: true
                icon: "󰊢"
                label: strings.t("tools.git.label")
                subtitle: strings.t("tools.git.desc")
                checked: Boolean(root.capabilities.git)
                interactiveRow: !operation.running
                onTriggered: root.toggleCapability("git", !Boolean(root.capabilities.git))
              }

              ToggleRow {
                Layout.fillWidth: true
                icon: "󰈙"
                label: strings.t("tools.docs.label")
                subtitle: strings.t("tools.docs.desc")
                checked: Boolean(root.capabilities.documents)
                interactiveRow: !operation.running
                onTriggered: root.toggleCapability("documents", !Boolean(root.capabilities.documents))
              }

              ToggleRow {
                Layout.fillWidth: true
                icon: "󰚀"
                label: strings.t("tools.ocr.label")
                subtitle: strings.t("tools.ocr.desc")
                checked: Boolean(root.capabilities.ocr)
                interactiveRow: !operation.running
                onTriggered: root.toggleCapability("ocr", !Boolean(root.capabilities.ocr))
              }

              ToggleRow {
                Layout.fillWidth: true
                icon: "󰍛"
                label: strings.t("tools.health.label")
                subtitle: strings.t("tools.health.desc")
                checked: Boolean(root.capabilities.health)
                interactiveRow: !operation.running
                onTriggered: root.toggleCapability("health", !Boolean(root.capabilities.health))
              }

              ToggleRow {
                Layout.fillWidth: true
                icon: "󰅌"
                label: strings.t("tools.clipboard.label")
                subtitle: strings.t("tools.clipboard.desc")
                checked: Boolean(root.capabilities.clipboard)
                interactiveRow: !operation.running
                onTriggered: root.toggleCapability("clipboard", !Boolean(root.capabilities.clipboard))
              }
            }

            Ui.PanelSeparator {
              Layout.fillWidth: true
              foreground: root.foreground
            }

            RowLayout {
              Layout.fillWidth: true
              Ui.PanelSectionHeader {
                Layout.fillWidth: true
                foreground: root.foreground
                fontFamily: root.fontFamily
                text: strings.t("tools.activityHeader")
              }
              GhostButton {
                text: strings.t("tools.clear")
                visible: root.activity.length > 0
                enabled: !operation.running
                onClicked: root.clearActivity()
              }
            }

            ColumnLayout {
              Layout.fillWidth: true
              spacing: Commons.Style.space(4)

              Repeater {
                model: root.activity
                delegate: RowLayout {
                  required property var modelData
                  Layout.fillWidth: true
                  spacing: Commons.Style.space(6)
                  Text {
                    textFormat: Text.PlainText
                    text: modelData.ok ? "●" : "✕"
                    color: modelData.ok ? root.accent : root.urgent
                    font.family: root.fontFamily
                    font.pixelSize: Commons.Style.font.caption
                  }
                  Text {
                    Layout.fillWidth: true
                    textFormat: Text.PlainText
                    text: (modelData.time !== "" ? modelData.time + " · " : "") + modelData.tools
                    color: root.foreground
                    font.family: root.fontFamily
                    font.pixelSize: Commons.Style.font.caption
                    elide: Text.ElideRight
                  }
                  Text {
                    textFormat: Text.PlainText
                    text: modelData.ms + "ms"
                    color: root.mutedText
                    font.family: root.fontFamily
                    font.pixelSize: Commons.Style.font.caption
                  }
                }
              }

              CopyText {
                Layout.fillWidth: true
                visible: root.activity.length === 0
                color: root.mutedText
                font.pixelSize: Commons.Style.font.caption
                text: strings.t("tools.noActivity")
              }
            }
          }

          // === TAB 3: CONNECT ===
          ColumnLayout {
            Layout.fillWidth: true
            visible: root.page === "connect"
            spacing: Commons.Style.space(8)

            RowLayout {
              Layout.fillWidth: true
              spacing: Commons.Style.space(4)
              TabButton {
                Layout.fillWidth: true
                text: strings.t("connect.local")
                selected: !root.remote
                onClicked: { root.remote = false; root.copied = false }
              }
              TabButton {
                Layout.fillWidth: true
                text: strings.t("connect.ssh")
                selected: root.remote
                onClicked: { root.remote = true; root.copied = false }
              }
            }

            CopyText {
              Layout.fillWidth: true
              color: root.mutedText
              font.pixelSize: Commons.Style.font.caption
              text: root.remote ? strings.t("connect.sshHint") : strings.t("connect.localHint")
            }

            Editor {
              id: example
              Layout.fillWidth: true
              visible: text !== ""
              readOnly: true
              padding: Commons.Style.space(10)
              Accessible.name: "MCP connection JSON"
              text: root.remote ? root.remoteExample : root.localExample
              background: Rectangle {
                radius: Commons.Style.cornerRadius
                color: Commons.Style.controlFill(false, false, root.foreground, root.accent)
                border.color: Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.16)
              }
            }

            TabButton {
              Layout.fillWidth: true
              selected: true
              text: root.copied ? strings.t("connect.copied") : strings.t("connect.copyJson")
              enabled: example.text !== ""
              onClicked: { example.selectAll(); example.copy(); example.deselect(); root.copied = true }
            }
          }
        }
      }

      // Subtle footer bar
      Ui.PanelSeparator {
        Layout.fillWidth: true
        foreground: root.foreground
      }

      RowLayout {
        Layout.fillWidth: true
        spacing: Commons.Style.space(6)
        Text {
          Layout.fillWidth: true
          textFormat: Text.PlainText
          font.family: root.fontFamily
          font.pixelSize: Commons.Style.font.caption
          color: root.hasError ? root.urgent : root.mutedText
          elide: Text.ElideRight
          text: operation.running
            ? (root.actionKind === "status" ? "Syncing…" : "Applying…")
            : (root.message !== "" ? (root.hasError ? "Error: " + root.message : root.message) : "read-only · QuickJS + seccomp")
        }
        Text {
          textFormat: Text.PlainText
          font.family: root.fontFamily
          font.pixelSize: Commons.Style.font.caption
          color: root.hasActiveAccess ? root.accent : root.mutedText
          text: root.hasActiveAccess ? "● LIVE" : "○ OFF"
        }
      }
    }
  }
}
