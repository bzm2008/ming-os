#!/usr/bin/python3
"""Reproducible Ming changes to Calamares 3.3.14. GPL-3.0-or-later.

Applied to Debian's hash-pinned sources in the temporary image builder only.
The stock partition plugin stays installed. The live wizard searches this
locally built override first. Missing policy signals block guided installs.
"""
import hashlib
from pathlib import Path
import sys


def change(source, old, new):
    if source.count(old) != 1:
        raise ValueError("unexpected Calamares source shape")
    return source.replace(old, new)


def policy(choice, core):
    if (hashlib.sha256(choice.encode()).hexdigest() != "03345ca17592ebae02613c470e0b83f87eae307a6b21b3978cef26ef6e180c65"
            or hashlib.sha256(core.encode()).hexdigest() != "b3c9c78baab417cbdfd6e431219e06bbe9f5496864b5c4eda611a3bedfbe59c0"):
        raise ValueError("unreviewed Calamares version")
    choice = change(choice, "#include <QDir>", "#include <QDir>\n#include <QFile>\n#include <QFileInfo>")
    # This image has no upstream Welcome module to enforce requiredStorage.
    # Check the actual selected disk before offering Erase. The root job
    # independently repeats this check after binding device identity.
    before = '''    updateActionDescriptionsTr();

#ifdef DEBUG_PARTITION_UNSAFE'''
    choice = change(choice, before, '''    updateActionDescriptionsTr();
    if ( !m_config->allowManualPartitioning() )
    {
        const QString mingDisk = QFileInfo( currentDevice->deviceNode() ).fileName();
        QFile mingSize( QStringLiteral( "/sys/class/block/" ) + mingDisk + QStringLiteral( "/size" ) );
        bool validSize = false;
        const auto mingSectors = mingSize.open( QIODevice::ReadOnly )
            ? mingSize.readAll().trimmed().toULongLong( &validSize ) : 0ULL;
        if ( !validSize || mingSectors < 28ULL * 1024 * 1024 * 1024 / 512 )
        {
            m_config->setInstallChoice( InstallChoice::NoChoice );
            checkInstallChoiceRadioButton( InstallChoice::NoChoice );
            hideButtons();
            m_messageLabel->setText( validSize
                ? QStringLiteral( "目标磁盘太小。整盘安装至少需要 28 GiB。请选择更大的磁盘，或关机后扩容虚拟硬盘。尚未更改磁盘。" )
                : QStringLiteral( "无法读取磁盘容量。请检查设备连接并重新选择。尚未更改磁盘。" ) );
            m_messageLabel->show();
            updateNextEnabled();
            return;
        }
        m_messageLabel->hide();
    }

#ifdef DEBUG_PARTITION_UNSAFE''')
    # The two Ming wizard cards describe different disk safety policies.
    # Do not surface stock replacement/resize shortcuts in either recipe, or
    # a disk erase in manual mode, even on a table type mismatch.
    before = """    if ( m_somethingElseButton->isHidden() && m_alongsideButton->isHidden() && m_replaceButton->isHidden()
         && m_eraseButton->isHidden() )"""
    choice = change(choice, before, '''
    force_uncheck( m_grp, m_replaceButton ); // Ming uses manual only
    force_uncheck( m_grp, m_alongsideButton ); // Ming uses manual only
    if ( m_config->allowManualPartitioning() )
    {
        force_uncheck( m_grp, m_eraseButton ); // Ming preserve mode
        m_somethingElseButton->setText( QStringLiteral(
            "<strong>手动分区</strong><br/>选择空闲空间，或编辑已有 ext4 分区并将挂载点设为 /。" ) );
    }

''' + before)
    before = "        PartitionActions::Choices::AutoPartitionOptions options {"
    choice = change(choice, before, '''        // Snapshot the kernel device generation at selection, before confirmation.
        const auto mingChoice = selectedDevice() ? selectedDevice()->deviceNode() : QString();
        const auto mingBase = QStringLiteral( "/sys/class/block/" ) + QFileInfo( mingChoice ).fileName();
        QFile generation( mingBase + QStringLiteral( "/diskseq" ) );
        gs->insert( "mingChoice", mingChoice );
        gs->insert( "mingDiskSeq", generation.open( QIODevice::ReadOnly )
            ? QString::fromLatin1( generation.readAll().trimmed() ) : QString() );
''' + before)
    before = '    gs->insert( "luksPassphrase", storedLuksPassphrase );'
    choice = change(choice, before, before + '''
    const bool guidedErase = m_config->installChoice() == InstallChoice::Erase;
    gs->insert( "mingErase", guidedErase );
    gs->insert( "mingSelected", selectedDevice() ? selectedDevice()->deviceNode() : QString() );
''')
    choice = change(choice, '            if ( m_bootloaderComboBox.isNull() )',
                    '            if ( guidedErase || m_bootloaderComboBox.isNull() )')
    # Remove the independent boot destination from whole-disk Erase only.
    # Keep manual, alongside and replace choices explicit.
    before = '''        if ( !m_isEfi )
        {
            layout->addWidget( createBootloaderPanel() );
        }

        m_previewAfterFrame->show();
        m_previewAfterLabel->show();

        if ( m_config->installChoice() == InstallChoice::Erase )'''
    choice = change(choice, before, '''        if ( m_config->installChoice() == InstallChoice::Erase )
        {
            auto* targetLabel = new QLabel( m_previewAfterFrame );
            targetLabel->setTextFormat( Qt::PlainText );
            targetLabel->setText( QStringLiteral( "引导程序与系统安装在同一块磁盘  " )
                                  + selectedDevice()->deviceNode() );
            layout->addWidget( targetLabel );
        }
        else if ( !m_isEfi )
        {
            layout->addWidget( createBootloaderPanel() );
        }

        m_previewAfterFrame->show();
        m_previewAfterLabel->show();

        if ( m_config->installChoice() == InstallChoice::Erase )''')
    core = change(core, '#include "core/BootLoaderModel.h"',
                  '#include "core/BootLoaderModel.h"\n#include "GlobalStorage.h"\n#include "JobQueue.h"')
    before = '    lst << Calamares::job_ptr( new FillGlobalStorageJob( config, devices, m_bootLoaderInstallPath ) );'
    core = change(core, before, '''    // Bind the actual queued writes, independently of the visible device combo.
    QStringList mingWriteDevices;
    for ( const auto* info : m_deviceInfos )
    {
        if ( info->isDirty() )
            mingWriteDevices << info->device.data()->deviceNode();
    }
    auto* mingStorage = Calamares::JobQueue::instance()->globalStorage();
    mingStorage->insert( "mingWriteDevices", mingWriteDevices.join( QLatin1Char( ',' ) ) );
    mingStorage->insert( "mingPlannedLoader", m_bootLoaderInstallPath );
    // Manual uses PartitionPage rather than ChoicePage::onLeave. Bind the
    // actual planned root/ESP from the partition model, not the disk selector.
    const bool mingManual = config->installChoice() == Config::InstallChoice::Manual;
    mingStorage->insert( "mingManual", mingManual );
    if ( mingManual )
    {
        const auto* root = findPartitionByMountPoint( QStringLiteral( "/" ) );
        mingStorage->insert( "mingManualRootDisk", root ? root->devicePath() : QString() );
        mingStorage->insert( "mingManualRootBytes", root ? QString::number( root->capacity() ) : QString() );
        mingStorage->insert( "mingManualRootExt4", root && root->fileSystem().type() == FileSystem::Type::Ext4 );
        const auto* esp = findPartitionByMountPoint( QStringLiteral( "/boot/efi" ) );
        mingStorage->insert( "mingManualEspDisk", esp ? esp->devicePath() : QString() );
        mingStorage->insert( "mingManualEspSafe", esp && PartUtils::isEfiFilesystemSuitableType( esp )
            && PartUtils::isEfiBootable( esp ) && PartUtils::isEfiFilesystemMinimumSize( esp )
            && ( isPartitionNew( esp ) || !PartitionInfo::format( esp ) ) );
    }
''' + before)
    return choice, core


def slot_alignment(layout):
    """Round only percentage-sized A/B lengths in the automatic Ming recipe."""
    if hashlib.sha256(layout.encode()).hexdigest() != "9dfcab0b1fd5f77f174fe06abb9cab9cdcc1649012c713018be990ef4ae1668b":
        raise ValueError("unreviewed Calamares layout")
    before = """            partSectorsMap.insert( &entry, sectors );
        }
    }

    auto correctFS"""
    return change(layout, before, """            // Percent calculations can leave the following slot and home
            // on sub-4K boundaries. Only shrink Ming's newly allocated slots,
            // and only down to their explicit minimum. Home gets the tail.
            if ( ( entry.partLabel == QStringLiteral( "MING-ROOT-A" )
                   || entry.partLabel == QStringLiteral( "MING-ROOT-B" ) )
                 && entry.partMinSize.isValid() )
            {
                const qint64 logical = dev->logicalSize();
                if ( logical > 0 && ( 1024 * 1024 ) % logical == 0 )
                {
                    const qint64 unit = ( 1024 * 1024 ) / logical;
                    const qint64 aligned = sectors - sectors % unit;
                    if ( aligned >= entry.partMinSize.toSectors( totalSectors, logical ) )
                    {
                        sectors = aligned;
                    }
                }
            }
""" + before)


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve(strict=True) / "src/modules/partition"
    paths = [root / "gui/ChoicePage.cpp", root / "core/PartitionCoreModule.cpp", root / "core/PartitionLayout.cpp"]
    if any(p.is_symlink() or not p.is_file() for p in paths):
        raise SystemExit("invalid source")
    patched = (*policy(*(p.read_text() for p in paths[:2])), slot_alignment(paths[2].read_text()))
    for path, text in zip(paths, patched, strict=True):
        path.write_text(text)
