#include "fixture.h"
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QTimer>
#include <QWindow>
#include <cstdio>

namespace {
// 宿主只取自身表单状态，不接收观察器或外界传回的结果。
QJsonObject checkpoint(Fixture &f) {
    auto draft = [&](int row, int col) {
        auto *editor = qobject_cast<QSpinBox *>(f.grid.indexWidget(f.projected(row, col)));
        return editor ? editor->value() : -1;
    };
    QJsonArray values;
    for (int r = 0; r < f.source.rowCount(); ++r)
        for (int c = 0; c < f.source.columnCount(); ++c)
            values.append(f.source.index(r, c).data().toInt());
    return {{"values", values}, {"widgets", QApplication::allWidgets().size()},
            {"focus", QApplication::focusWidget() == &f.first && QApplication::focusWindow() == f.root.windowHandle()},
            {"drafts", QJsonArray{draft(5,1), draft(7,3)}},
            {"editors", QJsonArray{f.first.value(), f.twin.value(), f.dial.value(), f.choice.currentIndex()}},
            {"selection", f.grid.selectionModel()->selectedIndexes().size() == 2
                && f.grid.selectionModel()->isSelected(f.projected(5,1))
                && f.grid.selectionModel()->isSelected(f.projected(7,3)) && f.grid.currentIndex() == f.projected(5,1)}};
}
} // namespace

// 纯 Qt 表单，无观察器头文件、载入调用、共享入口和业务对象导出。
int main(int argc, char **argv) {
    if (qgetenv("QT_QPA_PLATFORM") != "offscreen" || qgetenv("NOWTIME_NATIVE_FIXTURE") != "24"
        || qgetenv("QSG_RHI_BACKEND") != "software" || qgetenv("QT_QUICK_BACKEND") != "software"
        || QByteArray(qVersion()) != "5.15.2") return 2;
    QApplication app(argc, argv);
    if (argc != 1 || app.platformName() != "offscreen") return 3;
    Fixture host;
    const auto before = checkpoint(host);
    int writes = 0, changes = 0;
    QObject::connect(&host.source, &QStandardItemModel::dataChanged, &app, [&] { ++writes; });
    QObject::connect(&app, &QApplication::focusChanged, &app, [&] { ++changes; });
    QTimer::singleShot(180, &app, [&] {
        const auto after = checkpoint(host);
        QJsonObject report{{"sender", "host"}, {"qt", qVersion()}, {"platform", app.platformName()},
                           {"scale", host.root.devicePixelRatioF()}, {"state", after}, {"stable", before == after},
                           {"writes", writes}, {"focusChanges", changes}};
        const auto data = QJsonDocument(report).toJson(QJsonDocument::Compact);
        std::printf("%s\n", data.constData());
        std::fflush(stdout);
        app.quit();
    });
    return app.exec();
}
