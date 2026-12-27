#include "discovery.h"
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <cstdio>

namespace discovery {
// 独立报告可见的关系证据，不读取宿主验证数据，不把定位关系当作操作权限。
void onReady(QObject *, Read read, const QString &spec) {
    const Snapshot *s = read(All, 0, 0);
    if (!s) return;
    QJsonArray links;
    for (const auto &link : s->links) {
        if (!link.widget || !link.owner || !link.source.isValid()) return;
        links.append(QJsonObject{{"route", int(link.path)}, {"depth", link.chain.size()},
                     {"widget", link.widget->metaObject()->className()},
                     {"owner", link.owner->metaObject()->className()},
                     {"row", link.source.row()}, {"column", link.source.column()},
                     {"projectedRow", link.projected.row()}, {"projectedColumn", link.projected.column()}});
    }
    QJsonObject report{{"sender", "module"}, {"spec", spec}, {"links", links}, {"startup", s->startup},
                       {"limited", s->sawLimit}, {"allBindingsKnown", s->allBindingsKnown},
                       {"skipped", s->skippedObjects}, {"unresolved", s->unresolved},
                       {"mappers", s->knownMappers}, {"eventWitnesses", s->liveWitnesses}};
    const auto data = QJsonDocument(report).toJson(QJsonDocument::Compact);
    std::printf("%s\n", data.constData());
    std::fflush(stdout);
}
} // namespace discovery
