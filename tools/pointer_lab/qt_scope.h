// 仅用于已核对构建的自有离屏 Qt 实验。私有 SDK 头与加载的运行库必须精确匹配。
#pragma once

#include <QtWidgets/private/qgraphicsscene_p.h>
#include <QtCore/QPointer>

// 在 Qt 5、6 的实验上共用同一段实现。不对二进制偏移做任何假设。
using Anchors = QHash<QGraphicsItem *, QPointF>;

inline Anchors &sceneAnchors(QGraphicsScene &scene) {
    return static_cast<QGraphicsScenePrivate *>(QObjectPrivate::get(&scene))->movingItemsInitialPositions;
}

// 只在同步事件期间借用移动基准表。原选择、焦点、鼠标捕获栈和作品数据仍由宿主管理。
class LocalAnchors final {
    QPointer<QGraphicsScene> owner;
    Anchors &device;
public:
    LocalAnchors(QGraphicsScene &scene, Anchors &local) : owner(&scene), device(local) {
        sceneAnchors(scene).swap(device);
    }
    ~LocalAnchors() {
        if (owner)
            sceneAnchors(*owner).swap(device);
    }
    LocalAnchors(const LocalAnchors &) = delete;
    LocalAnchors &operator=(const LocalAnchors &) = delete;
};
