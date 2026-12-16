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
  readonly property string trimmedFilter: filterQuery.trim()
  readonly property bool canAddPath: trimmedFilter.startsWith("/") || trimmedFilter.startsWith("~/")
  readonly property string helper: decodeURIComponent(Qt.resolvedUrl("scripts/scope-config.py").toString().slice(7))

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
        message = "Added and enabled immediately."
      } else if (actionKind === "toggle") {
        message = "Updated live."
      } else if (actionKind === "set-capability") {
        message = "Tool capability updated live."
      } else if (actionKind === "clear-activity") {
        message = "Recent activity cleared."
      } else if (actionKind === "clear") {
        message = "All search folders disabled (live)."
      } else if (actionKind === "save") {
        message = "Saved. Changes apply immediately to connected MCP clients."
      }
    } catch (error) {
      if (actionKind === "status") {
        ready = false
        syncHostBadge(false, 0, true)
      }
      hasError = true
      message = "Could not read the scope helper. Check that python3 and the plugin files are available."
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
      root.message = "The scope helper did not respond. Check python3 and reload."
    }
  }

  component CopyText: Text {
    color: root.foreground
    font.family: root.fontFamily
    font.pixelSize: Commons.Style.font.body
    textFormat: Text.PlainText
    wrapMode: Text.Wrap
  }

  component Action: Ui.Button {
    focusable: true
    bordered: true
    foreground: root.foreground
    accent: root.accent
  }

  component Editor: Controls.TextArea {
    font.family: root.fontFamily
    font.pixelSize: Commons.Style.font.body
    color: root.foreground
    selectionColor: Commons.Style.selectionFillFor(root.foreground, root.accent)
    selectByMouse: true
    textFormat: TextEdit.PlainText
    wrapMode: TextEdit.Wrap
  }

  Ui.KeyboardPanel {
    id: popup
    anchorItem: root.anchorItem
    owner: root.hostWidget || root
    bar: root.bar
    open: root.opened
    focusTarget: scopesTab
    contentWidth: fittedContentWidth(Commons.Style.space(460))
    contentHeight: fittedContentHeight(contents.implicitHeight + bodyContent.implicitHeight, Commons.Style.space(560))

    ColumnLayout {
      id: contents
      anchors.fill: parent
      spacing: Commons.Style.space(8)
      Keys.onEscapePressed: root.close()

      CopyText {
        Layout.fillWidth: true
        text: strings.t("panel.title")
        font.pixelSize: Commons.Style.font.subtitle
        font.bold: true
      }

      RowLayout {
        Layout.fillWidth: true
        Action {
          id: scopesTab
          Layout.fillWidth: true
          text: strings.t("tab.scopes")
          selected: root.page === "scopes"
          onClicked: root.showPage("scopes")
        }
        Action {
          Layout.fillWidth: true
          text: strings.t("tab.tools")
          selected: root.page === "tools"
          onClicked: root.showPage("tools")
        }
        Action {
          Layout.fillWidth: true
          text: strings.t("tab.connect")
          selected: root.page === "connect"
          onClicked: root.showPage("connect")
        }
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
          width: body.width - Commons.Style.space(8)
          spacing: Commons.Style.space(8)

          ColumnLayout {
            Layout.fillWidth: true
            visible: root.page === "scopes"
            spacing: Commons.Style.space(8)

            CopyText {
              Layout.fillWidth: true
              font.bold: true
              text: !root.ready ? (operation.running ? strings.t("status.reading") : strings.t("status.unavailable"))
                : !root.explicitScopes ? strings.t("status.defaultHome")
                : root.enabledCount === 0 ? strings.t("status.off")
                : strings.tn("status.activeFolders", root.enabledCount).arg(Commons.I18n.formatNumber(root.enabledCount))
            }
            CopyText {
              Layout.fillWidth: true
              text: strings.t("scopes.policyNote")
            }

            RowLayout {
              Layout.fillWidth: true
              visible: root.ready
              spacing: Commons.Style.space(6)
              Ui.TextField {
                id: filterField
                Layout.fillWidth: true
                foreground: root.foreground
                accent: root.accent
                placeholderText: strings.t("scopes.filterPlaceholder")
                enabled: !operation.running
                onTextChanged: root.filterQuery = text
                onAccepted: if (root.canAddPath && !operation.running) root.addCustomFolder(root.trimmedFilter)
              }
              Action {
                visible: root.canAddPath
                text: strings.t("scopes.add")
                enabled: !operation.running
                onClicked: root.addCustomFolder(root.trimmedFilter)
              }
            }

            RowLayout {
              Layout.fillWidth: true
              spacing: Commons.Style.space(6)
              Action {
                Layout.fillWidth: true
                text: strings.t("scopes.offKill")
                enabled: root.ready && !operation.running && (!root.explicitScopes || root.enabledCount > 0)
                onClicked: root.clearAll()
              }
              Action {
                Layout.fillWidth: true
                text: root.dirty ? strings.t("scopes.discardReload") : strings.t("scopes.reload")
                enabled: !operation.running
                onClicked: root.runAction("status", null)
              }
              Action {
                Layout.fillWidth: true
                text: root.showRaw ? strings.t("scopes.hideRaw") : strings.t("scopes.rawList")
                selected: root.showRaw
                enabled: root.ready && !operation.running
                onClicked: root.showRaw = !root.showRaw
              }
            }

            Ui.PanelSectionHeader {
              Layout.fillWidth: true
              visible: root.ready
              foreground: root.foreground
              fontFamily: root.fontFamily
              text: strings.t("scopes.sectionHeader")
            }

            ColumnLayout {
              Layout.fillWidth: true
              visible: root.ready
              spacing: Commons.Style.space(6)

              Repeater {
                model: root.visibleRepos
                delegate: Ui.Toggle {
                  required property var modelData
                  Layout.fillWidth: true
                  foreground: root.foreground
                  accent: root.accent
                  fontFamily: root.fontFamily
                  label: modelData.name
                  description: modelData.blocked
                    ? strings.t("scopes.excludedPolicy")
                    : (modelData.source === "custom"
                      ? modelData.path
                      : ((modelData.isGit ? "git · " : "") + modelData.parent))
                  checked: Boolean(modelData.enabled)
                  opacity: modelData.blocked ? 0.5 : 1.0
                  enabled: !operation.running
                  onClicked: {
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
                text: strings.t("scopes.rawHint")
              }
              Controls.ScrollView {
                Layout.fillWidth: true
                Layout.preferredHeight: Commons.Style.space(110)
                contentWidth: availableWidth
                background: Rectangle {
                  radius: Commons.Style.cornerRadius
                  color: Commons.Style.controlFill(scopeEditor.activeFocus, false, root.foreground, root.accent)
                  border.color: scopeEditor.activeFocus
                    ? root.accent
                    : Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.3)
                }
                Editor {
                  id: scopeEditor
                  text: root.draft
                  Accessible.name: "Search folder paths"
                  readOnly: operation.running
                  background: null
                  onTextChanged: if (activeFocus) root.draft = text
                }
              }
              Action {
                Layout.fillWidth: true
                text: strings.t("scopes.saveRaw")
                enabled: root.dirty && !operation.running
                onClicked: root.saveRaw()
              }
            }

            CopyText {
              Layout.fillWidth: true
              color: root.hasError ? root.urgent : root.foreground
              text: operation.running ? (root.actionKind === "status" ? "Reading config…" : "Applying scopes…")
                : root.message !== "" ? (root.hasError ? "Error: " + root.message : root.message)
                : "Config: " + root.configPath
            }
          }

          ColumnLayout {
            Layout.fillWidth: true
            visible: root.page === "tools"
            spacing: Commons.Style.space(8)

            CopyText {
              Layout.fillWidth: true
              text: strings.t("tools.intro")
            }

            Ui.PanelSectionHeader {
              Layout.fillWidth: true
              foreground: root.foreground
              fontFamily: root.fontFamily
              text: strings.t("tools.sectionHeader")
            }

            Ui.Toggle {
              Layout.fillWidth: true
              foreground: root.foreground
              accent: root.accent
              fontFamily: root.fontFamily
              label: strings.t("tools.git.label")
              description: strings.t("tools.git.desc")
              checked: Boolean(root.capabilities.git)
              enabled: !operation.running
              onClicked: root.toggleCapability("git", !Boolean(root.capabilities.git))
            }

            Ui.Toggle {
              Layout.fillWidth: true
              foreground: root.foreground
              accent: root.accent
              fontFamily: root.fontFamily
              label: strings.t("tools.docs.label")
              description: strings.t("tools.docs.desc")
              checked: Boolean(root.capabilities.documents)
              enabled: !operation.running
              onClicked: root.toggleCapability("documents", !Boolean(root.capabilities.documents))
            }

            Ui.Toggle {
              Layout.fillWidth: true
              foreground: root.foreground
              accent: root.accent
              fontFamily: root.fontFamily
              label: strings.t("tools.ocr.label")
              description: strings.t("tools.ocr.desc")
              checked: Boolean(root.capabilities.ocr)
              enabled: !operation.running
              onClicked: root.toggleCapability("ocr", !Boolean(root.capabilities.ocr))
            }

            Ui.Toggle {
              Layout.fillWidth: true
              foreground: root.foreground
              accent: root.accent
              fontFamily: root.fontFamily
              label: strings.t("tools.health.label")
              description: strings.t("tools.health.desc")
              checked: Boolean(root.capabilities.health)
              enabled: !operation.running
              onClicked: root.toggleCapability("health", !Boolean(root.capabilities.health))
            }

            Ui.Toggle {
              Layout.fillWidth: true
              foreground: root.foreground
              accent: root.accent
              fontFamily: root.fontFamily
              label: strings.t("tools.clipboard.label")
              description: strings.t("tools.clipboard.desc")
              checked: Boolean(root.capabilities.clipboard)
              enabled: !operation.running
              onClicked: root.toggleCapability("clipboard", !Boolean(root.capabilities.clipboard))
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
              Action {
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
                delegate: CopyText {
                  required property var modelData
                  Layout.fillWidth: true
                  font.pixelSize: Commons.Style.font.caption
                  text: (modelData.time !== "" ? modelData.time + " · " : "")
                    + modelData.tools + " (" + modelData.calls + " call" + (modelData.calls === 1 ? "" : "s")
                    + ", " + modelData.ms + "ms) · " + (modelData.ok ? "ok" : ("err: " + modelData.error))
                }
              }

              CopyText {
                Layout.fillWidth: true
                visible: root.activity.length === 0
                font.pixelSize: Commons.Style.font.caption
                text: strings.t("tools.noActivity")
              }
            }

            CopyText {
              Layout.fillWidth: true
              visible: root.message !== ""
              color: root.hasError ? root.urgent : root.foreground
              text: root.hasError ? "Error: " + root.message : root.message
            }
          }

          ColumnLayout {
            Layout.fillWidth: true
            visible: root.page === "connect"
            spacing: Commons.Style.space(8)

            RowLayout {
              Layout.fillWidth: true
              Action {
                Layout.fillWidth: true
                text: strings.t("connect.local")
                selected: !root.remote
                onClicked: { root.remote = false; root.copied = false }
              }
              Action {
                Layout.fillWidth: true
                text: strings.t("connect.ssh")
                selected: root.remote
                onClicked: { root.remote = true; root.copied = false }
              }
            }
            CopyText {
              Layout.fillWidth: true
              text: root.remote ? strings.t("connect.sshHint") : strings.t("connect.localHint")
            }
            CopyText {
              Layout.fillWidth: true
              text: strings.t("connect.manualNote")
            }
            CopyText {
              Layout.fillWidth: true
              visible: example.text === ""
              text: operation.running ? "Preparing connection example…" : "Connection example unavailable. Reload from Scopes."
            }
            Action {
              text: root.copied ? strings.t("connect.copied") : strings.t("connect.copyJson")
              enabled: example.text !== ""
              onClicked: { example.selectAll(); example.copy(); example.deselect(); root.copied = true }
            }
            Editor {
              id: example
              Layout.fillWidth: true
              visible: text !== ""
              readOnly: true
              padding: Commons.Style.space(8)
              Accessible.name: "MCP connection JSON"
              text: root.remote ? root.remoteExample : root.localExample
              background: Rectangle {
                radius: Commons.Style.cornerRadius
                color: Commons.Style.controlFill(false, false, root.foreground, root.accent)
                border.color: Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.25)
              }
            }
          }
        }
      }
    }
  }
}
