#pragma once

// 被观察的普通 Qt 表单。没有发现组件的头文件、登记函数、对象名或特殊派生控件。
#include <QApplication>
#include <QComboBox>
#include <QDataWidgetMapper>
#include <QDial>
#include <QHeaderView>
#include <QIdentityProxyModel>
#include <QSlider>
#include <QSortFilterProxyModel>
#include <QSpinBox>
#include <QStandardItemModel>
#include <QStyledItemDelegate>
#include <QTableView>
#include <QTransposeProxyModel>
#include <optional>

struct Fixture {
    QWidget root;
    QStandardItemModel source{13, 5}, alternative{13, 5};
    QSortFilterProxyModel order;
    QTransposeProxyModel transpose;
    QIdentityProxyModel mirror;
    QTableView grid{&root};
    QComboBox choice{&root};
    QSlider first{Qt::Horizontal, &root};
    QSlider twin{Qt::Horizontal, &root};
    QDial dial{&root};
    QDataWidgetMapper regular{&root};
    std::optional<QDataWidgetMapper> freeMapper;

    Fixture() {
        for (auto *model : {&source, &alternative}) {
            for (int r = 0; r < model->rowCount(); ++r) {
                for (int c = 0; c < model->columnCount(); ++c)
                    model->setData(model->index(r, c), 700);
                model->setData(model->index(r, 0), r, Qt::UserRole);
            }
        }
        root.resize(844, 478);
        order.setSortRole(Qt::UserRole);
        order.setSourceModel(&source);
        order.sort(0, Qt::DescendingOrder);
        transpose.setSourceModel(&order);
        mirror.setSourceModel(&transpose);
        grid.setGeometry(15, 20, 780, 229);
        grid.setModel(&mirror);
        grid.horizontalHeader()->setDefaultSectionSize(50);
        grid.verticalHeader()->setDefaultSectionSize(30);
        grid.setEditTriggers(QAbstractItemView::NoEditTriggers);
        grid.setSelectionMode(QAbstractItemView::ExtendedSelection);
        choice.setGeometry(28, 286, 155, 39);
        choice.setModel(&order);
        choice.setModelColumn(3);
        first.setGeometry(248, 276, 360, 56);
        twin.setGeometry(248, 350, 360, 56);
        dial.setGeometry(650, 265, 135, 135);
        for (auto *bar : {&first, &twin}) {
            bar->setRange(0, 1000);
            bar->setValue(700);
        }
        dial.setRange(0, 1000);
        regular.setModel(&source);
        regular.setSubmitPolicy(QDataWidgetMapper::ManualSubmit);
        regular.addMapping(&dial, 2);
        regular.setCurrentIndex(8);
        freeMapper.emplace();
        freeMapper->setModel(&mirror);
        freeMapper->setOrientation(Qt::Vertical);
        freeMapper->setSubmitPolicy(QDataWidgetMapper::ManualSubmit);
        bind(first, 5, 1);
        root.show();
        first.setFocus();
        QApplication::processEvents();
        refresh();
    }

    QModelIndex projected(int r, int c) const {
        return mirror.mapFromSource(transpose.mapFromSource(
            order.mapFromSource(order.sourceModel()->index(r, c))));
    }

    void refresh() {
        choice.setCurrentIndex(2);
        const auto firstIndex = projected(5, 1);
        const auto secondIndex = projected(7, 3);
        grid.setCurrentIndex(firstIndex);
        grid.selectionModel()->select(secondIndex, QItemSelectionModel::Select);
        grid.openPersistentEditor(firstIndex);
        grid.openPersistentEditor(secondIndex);
        QApplication::processEvents();
        if (auto *editor = qobject_cast<QSpinBox *>(grid.indexWidget(firstIndex)))
            editor->setValue(915);
        if (auto *editor = qobject_cast<QSpinBox *>(grid.indexWidget(secondIndex)))
            editor->setValue(414);
    }

    // 两个滑块的类型、取值和几何大小完全相同。真实映射可在不改变控件树时切换。
    void bind(QSlider &slider, int row, int field) {
        auto idx = projected(row, field);
        freeMapper->clearMapping();
        freeMapper->addMapping(&slider, idx.row());
        freeMapper->setCurrentIndex(idx.column());
    }

    void replaceSource() {
        order.setSourceModel(&alternative);
        order.sort(0, Qt::DescendingOrder);
        bind(first, 5, 1);
        refresh();
    }
};
