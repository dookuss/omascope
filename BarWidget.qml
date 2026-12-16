import QtQuick
import Quickshell.Io
import qs.Commons as Commons
import qs.Ui as Ui

Ui.BarWidget {
  id: root
  moduleName: "io.github.dookuss.omascope"

  Commons.Translations {
    id: strings
    directory: Qt.resolvedUrl("i18n")
  }

  readonly property bool opened: panel.item ? panel.item.opened : false
  readonly property bool popoutSwitchClosing: panel.item ? panel.item.popoutSwitchClosing : false
  readonly property string helper: decodeURIComponent(Qt.resolvedUrl("scripts/scope-config.py").toString().slice(7))

  property bool summaryReady: false
  property bool summaryExplicit: false
  property bool summaryError: false
  property int summaryCount: 0

  function open() { if (panel.item) panel.item.open() }
  function close() { if (panel.item) panel.item.close() }
  function toggle() { if (opened) close(); else open() }
  function closeForPopoutSwitch() { if (panel.item) panel.item.closeForPopoutSwitch() }

  function updateSummary(explicitScopes, count, hasError) {
    summaryReady = true
    summaryExplicit = explicitScopes
    summaryCount = count
    summaryError = hasError
  }

  function refreshSummary() {
    if (!probe.running) probe.running = true
  }

  readonly property string statusTooltip: {
    if (!summaryReady) return strings.t("tooltip.default")
    if (summaryError) return strings.t("tooltip.error")
    if (!summaryExplicit) return strings.t("tooltip.home")
    if (summaryCount === 0) return strings.t("tooltip.off")
    return strings.tn("tooltip.folders", summaryCount).arg(Commons.I18n.formatNumber(summaryCount))
  }

  implicitWidth: root.vertical ? root.barSize : button.implicitWidth
  implicitHeight: root.vertical ? button.implicitHeight : root.barSize

  Component.onCompleted: refreshSummary()

  Process {
    id: probe
    command: ["python3", "-B", root.helper, "status"]
    stdout: StdioCollector { id: probeOut; waitForEnd: true }
    onExited: {
      try {
        const result = JSON.parse(probeOut.text)
        if (result.error) {
          root.updateSummary(false, 0, true)
        } else {
          root.updateSummary(Boolean(result.explicit), Array.isArray(result.roots) ? result.roots.length : 0, false)
        }
      } catch (error) {
        root.updateSummary(false, 0, true)
      }
    }
  }

  Loader {
    id: panel
    visible: false
    sourceComponent: SearchPanel {
      bar: root.bar
      anchorItem: button
      hostWidget: root
    }
  }

  Ui.WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    fixedWidth: root.vertical ? root.barSize : -1
    fixedHeight: root.vertical ? -1 : root.barSize
    active: root.summaryReady && root.summaryError
    dimmed: root.summaryReady && !root.summaryError && root.summaryExplicit && root.summaryCount === 0
    text: "󰍉"
    tooltipText: root.statusTooltip
    onPressed: function(buttonCode) {
      if (buttonCode === Qt.LeftButton) root.toggle()
    }
  }
}
